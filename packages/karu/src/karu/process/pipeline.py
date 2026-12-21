"""Process pipelines (pipe) and concurrent subprocess pools (pool) for karu.process."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Self

from karu.process.errors import tag_pool_step
from karu.process.result import Result
from karu.process.runner import SCALAR_SEQ_TYPES, PendingProcess, _coerce_argv

__all__ = ["Pipe", "PipeStep", "Pool", "PoolResults", "pipe", "pool"]

type CommandSpec = Sequence[str] | str


@dataclass(frozen=True, slots=True)
class PipeStep:
    """Single step in a ``pipe()`` or ``pool()`` specification."""

    command: CommandSpec
    is_shell: bool
    proc: PendingProcess = field(default_factory=PendingProcess)
    name: str | int | None = None


def _coerce_step(
    spec: CommandSpec | PipeStep,
    *,
    name: str | int | None = None,
) -> PipeStep:
    if isinstance(spec, PipeStep):
        return spec if name is None else PipeStep(spec.command, spec.is_shell, spec.proc, name=name)
    if isinstance(spec, str):
        raise TypeError(
            "Bare string command is not allowed in pipe()/pool(); pass an argv sequence "
            "like ['cmd', arg] or use PipeStep(..., is_shell=True) / Pipe.shell(...) / "
            "Pool.shell(...)."
        )
    if isinstance(spec, Sequence) and not isinstance(spec, SCALAR_SEQ_TYPES):
        return PipeStep(command=tuple(spec), is_shell=False, name=name)
    raise TypeError(f"Expected command argv sequence or PipeStep; got {type(spec).__name__}.")


async def _run_step(step: PipeStep, *, stdin_data: bytes | str | None = None) -> Result:
    proc = step.proc if stdin_data is None else step.proc.input(stdin_data)
    if step.is_shell:
        if not isinstance(step.command, str):
            raise TypeError("Shell step command must be a string.")
        return await proc.shell(step.command)
    if isinstance(step.command, str):
        raise TypeError("Exec step command must be a sequence of argv strings.")
    return await proc.run(step.command)


def _append_step(
    steps: list[PipeStep],
    command: CommandSpec,
    *,
    is_shell: bool,
    proc: PendingProcess | None,
    name: str | int | None = None,
) -> None:
    steps.append(
        PipeStep(command=command, is_shell=is_shell, proc=proc or PendingProcess(), name=name)
    )


class Pipe:
    """Fluent builder for chaining subprocess stdout into the next step's stdin."""

    def __init__(self, *, stop_on_error: bool = True) -> None:
        self._steps: list[PipeStep] = []
        self.stop_on_error = stop_on_error

    @property
    def steps(self) -> tuple[PipeStep, ...]:
        return tuple(self._steps)

    def command(self, args: Sequence[str], *, proc: PendingProcess | None = None) -> Self:
        _append_step(self._steps, _coerce_argv(args, "Pipe.command"), is_shell=False, proc=proc)
        return self

    def shell(self, cmd: str, *, proc: PendingProcess | None = None) -> Self:
        _append_step(self._steps, cmd, is_shell=True, proc=proc)
        return self


class _NamedPoolEntry:
    def __init__(self, owner: Pool, key: str) -> None:
        self._owner = owner
        self._key = key

    def command(self, args: Sequence[str], *, proc: PendingProcess | None = None) -> Pool:
        return self._owner.command(args, name=self._key, proc=proc)

    def shell(self, cmd: str, *, proc: PendingProcess | None = None) -> Pool:
        return self._owner.shell(cmd, name=self._key, proc=proc)


class Pool:
    """Fluent builder for concurrent subprocess execution via ``pool()``."""

    def __init__(self) -> None:
        self._steps: list[PipeStep] = []
        self._keys: set[str | int] = set()

    @property
    def steps(self) -> tuple[PipeStep, ...]:
        return tuple(self._steps)

    def as_(self, name: str) -> _NamedPoolEntry:
        return _NamedPoolEntry(self, name)

    def _register(
        self,
        command: CommandSpec,
        *,
        is_shell: bool,
        name: str | None,
        proc: PendingProcess | None,
    ) -> Self:
        key: str | int = name if name is not None else len(self._steps)
        if key in self._keys:
            raise ValueError(f"Duplicate pool key: {key!r}.")
        self._keys.add(key)
        _append_step(self._steps, command, is_shell=is_shell, proc=proc, name=key)
        return self

    def command(
        self,
        args: Sequence[str],
        *,
        name: str | None = None,
        proc: PendingProcess | None = None,
    ) -> Self:
        return self._register(
            _coerce_argv(args, "Pool.command"), is_shell=False, name=name, proc=proc
        )

    def shell(
        self,
        cmd: str,
        *,
        name: str | None = None,
        proc: PendingProcess | None = None,
    ) -> Self:
        return self._register(cmd, is_shell=True, name=name, proc=proc)


class PoolResults:
    """Ordered mapping-like container of results returned by ``karu.process.pool()``."""

    def __init__(self, items: Mapping[str | int, Result]) -> None:
        self._items: dict[str | int, Result] = dict(items)

    def __getitem__(self, key: str | int) -> Result:
        return self._items[key]

    def __contains__(self, key: object) -> bool:
        return key in self._items

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[str | int]:
        return iter(self._items)

    def get(self, key: str | int, default: Result | None = None) -> Result | None:
        return self._items.get(key, default)

    def keys(self) -> list[str | int]:
        return list(self._items.keys())

    def values(self) -> list[Result]:
        return list(self._items.values())

    def items(self) -> list[tuple[str | int, Result]]:
        return list(self._items.items())

    @property
    def successful(self) -> bool:
        return all(res.successful for res in self._items.values())

    @property
    def failed(self) -> bool:
        return any(res.failed for res in self._items.values())

    def ensure_successful(self) -> Self:
        for res in self._items.values():
            res.ensure_successful()
        return self


async def pipe(
    steps_or_builder: Sequence[CommandSpec | PipeStep] | Callable[[Pipe], Any],
    *,
    input: str | bytes | None = None,
    stop_on_error: bool = True,
) -> Result:
    """Chain UTF-8 text commands sequentially, feeding each step's stdout to the next stdin.

    Binary output between stages is decoded as UTF-8 with replacement characters.
    """
    if callable(steps_or_builder):
        builder = Pipe(stop_on_error=stop_on_error)
        steps_or_builder(builder)
        steps = list(builder.steps)
        halt_on_error = builder.stop_on_error
    elif isinstance(steps_or_builder, Sequence) and not isinstance(
        steps_or_builder, SCALAR_SEQ_TYPES
    ):
        steps = [_coerce_step(item) for item in steps_or_builder]
        halt_on_error = stop_on_error
    else:
        raise TypeError("pipe() expects a sequence of steps or a builder callable.")
    if not steps:
        raise ValueError("pipe() requires at least one step.")

    result = await _run_step(steps[0], stdin_data=input)
    for step in steps[1:]:
        if halt_on_error and result.failed:
            return result
        result = await _run_step(step, stdin_data=result.stdout)
    return result


async def pool(
    tasks_or_builder: Mapping[str, CommandSpec | PipeStep]
    | Sequence[CommandSpec | PipeStep]
    | Callable[[Pool], Any],
) -> PoolResults:
    """Execute multiple subprocesses concurrently and return named/indexed ``PoolResults``."""
    if callable(tasks_or_builder):
        builder = Pool()
        tasks_or_builder(builder)
        entries = list(builder.steps)
    elif isinstance(tasks_or_builder, Mapping):
        entries = [_coerce_step(spec, name=key) for key, spec in tasks_or_builder.items()]
    elif isinstance(tasks_or_builder, Sequence) and not isinstance(
        tasks_or_builder, SCALAR_SEQ_TYPES
    ):
        entries = [
            _coerce_step(
                spec,
                name=spec.name if isinstance(spec, PipeStep) and spec.name is not None else idx,
            )
            for idx, spec in enumerate(tasks_or_builder)
        ]
    else:
        raise TypeError("pool() expects a mapping, sequence of steps, or builder callable.")
    if not entries:
        return PoolResults({})

    keys: list[str | int] = []
    seen: set[str | int] = set()
    for idx, step in enumerate(entries):
        key: str | int = step.name if step.name is not None else idx
        if key in seen:
            raise ValueError(f"Duplicate pool key: {key!r}.")
        seen.add(key)
        keys.append(key)

    async def _keyed(key: str | int, step: PipeStep) -> Result:
        try:
            return await _run_step(step)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            tag_pool_step(exc, key)
            raise

    tasks = [asyncio.create_task(_keyed(k, step)) for k, step in zip(keys, entries, strict=True)]
    try:
        results = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return PoolResults(dict(zip(keys, results, strict=True)))
