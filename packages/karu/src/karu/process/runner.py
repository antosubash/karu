"""Immutable fluent async subprocess runner with timeout and idle-timeout enforcement."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import os
import shlex
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Self

from karu._internal.fakes import active_process_fake
from karu.process.errors import ProcessTimeoutError
from karu.process.handle import (
    RunningProcess,
    _close_transport,
    _kill_process_group,
    _spawn_atomically,
    _terminate_and_reap,
    _write_stdin,
)
from karu.process.result import Result

__all__ = ["OutputCallback", "PendingProcess", "RunningProcess"]

type OutputCallback = Callable[[str], Any]


SCALAR_SEQ_TYPES = (str, bytes, bytearray, memoryview)


def _coerce_argv(args: Sequence[str], method: str) -> tuple[str, ...]:
    if isinstance(args, SCALAR_SEQ_TYPES):
        raise TypeError(
            f"{method}() expects a sequence of argv strings, not a bare "
            "str/bytes/bytearray/memoryview; pass [cmd] or use shell()."
        )
    return tuple(args)


def _command_text(command: str | tuple[str, ...]) -> str:
    return command if isinstance(command, str) else shlex.join(command)


def _short_command(command: str | tuple[str, ...], limit: int = 200) -> str:
    text = _command_text(command)
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass(frozen=True, slots=True)
class PendingProcess:
    """Immutable configuration builder for executing OS subprocesses."""

    _cwd: str | Path | None = None
    _timeout: float | None = None
    _idle_timeout: float | None = None
    _env: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    _input: bytes | None = field(default=None, repr=False)
    _quietly: bool = False
    _on_stdout: OutputCallback | None = None
    _on_stderr: OutputCallback | None = None

    def path(self, cwd: str | Path) -> Self:
        return replace(self, _cwd=cwd)

    def timeout(self, seconds: float | None) -> Self:
        return replace(self, _timeout=seconds)

    def idle_timeout(self, seconds: float | None) -> Self:
        return replace(self, _idle_timeout=seconds)

    def env(self, mapping: Mapping[str, str]) -> Self:
        merged = dict(self._env)
        for key, value in mapping.items():
            merged[str(key)] = str(value)
        return replace(self, _env=tuple(merged.items()))

    def input(self, data: str | bytes) -> Self:
        payload = data.encode("utf-8") if isinstance(data, str) else data
        return replace(self, _input=payload)

    def quietly(self, flag: bool = True) -> Self:
        return replace(self, _quietly=flag)

    def on_stdout(self, cb: OutputCallback) -> Self:
        return replace(self, _on_stdout=cb)

    def on_stderr(self, cb: OutputCallback) -> Self:
        return replace(self, _on_stderr=cb)

    def _build_env(self) -> dict[str, str] | None:
        if not self._env:
            return None
        merged = dict(os.environ)
        merged.update(dict(self._env))
        return merged

    async def _spawn(
        self,
        command: str | tuple[str, ...],
        *,
        capture: bool,
    ) -> asyncio.subprocess.Process:
        """Start ``command``: a string through the shell, a tuple as a program's arguments."""
        return await _spawn_atomically(self._spawn_raw(command, capture=capture))

    async def _spawn_raw(
        self,
        command: str | tuple[str, ...],
        *,
        capture: bool,
    ) -> asyncio.subprocess.Process:
        stdin_mode = (
            asyncio.subprocess.PIPE if self._input is not None else asyncio.subprocess.DEVNULL
        )
        out_mode = asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL
        cwd = os.fspath(self._cwd) if self._cwd is not None else None
        env_map = self._build_env()
        session_kwargs: dict[str, Any] = {"start_new_session": True} if os.name == "posix" else {}
        if isinstance(command, str):
            return await asyncio.create_subprocess_shell(
                command,
                stdin=stdin_mode,
                stdout=out_mode,
                stderr=out_mode,
                cwd=cwd,
                env=env_map,
                **session_kwargs,
            )
        return await asyncio.create_subprocess_exec(
            *command,
            stdin=stdin_mode,
            stdout=out_mode,
            stderr=out_mode,
            cwd=cwd,
            env=env_map,
            **session_kwargs,
        )

    async def _execute(self, command: str | tuple[str, ...]) -> Result:
        fake = active_process_fake()
        if fake is not None:
            return fake.handle(_command_text(command), cmd_repr=command)

        start_ns = time.monotonic_ns()
        loop = asyncio.get_running_loop()
        proc = await self._spawn(command, capture=True)
        out_chunks: list[str] = []
        err_chunks: list[str] = []
        timeout_reason: str | None = None
        total = asyncio.timeout(self._timeout)
        idle = asyncio.timeout(self._idle_timeout)

        async def _read_stream(
            stream: asyncio.StreamReader | None,
            chunks: list[str],
            callback: OutputCallback | None,
        ) -> None:
            if stream is None:
                return
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            while True:
                raw = await stream.read(4096)
                if raw and self._idle_timeout is not None:
                    # RuntimeError: a timeout already struck, so there is nothing to extend.
                    with contextlib.suppress(RuntimeError):
                        idle.reschedule(loop.time() + self._idle_timeout)
                text = decoder.decode(raw, final=not raw)
                if text:
                    chunks.append(text)
                    if callback is not None:
                        callback(text)
                if not raw:
                    break

        on_stdout = None if self._quietly else self._on_stdout
        on_stderr = None if self._quietly else self._on_stderr
        tasks = [
            asyncio.create_task(_write_stdin(proc.stdin, self._input)),
            asyncio.create_task(_read_stream(proc.stdout, out_chunks, on_stdout)),
            asyncio.create_task(_read_stream(proc.stderr, err_chunks, on_stderr)),
            asyncio.create_task(proc.wait()),
        ]
        finished = asyncio.gather(*tasks)
        try:
            try:
                # The streams count too: a background child can hold them open after exit.
                async with total, idle:
                    await asyncio.shield(finished)
            except TimeoutError:
                if idle.expired():
                    timeout_reason = f"Process exceeded idle timeout of {self._idle_timeout}s."
                elif total.expired():
                    timeout_reason = f"Process exceeded timeout of {self._timeout}s."
                else:
                    raise  # an output callback's own TimeoutError
                await _terminate_and_reap(proc)
                await asyncio.wait([finished], timeout=0.5)
                if finished.done():
                    finished.result()
                else:
                    _kill_process_group(proc)
        except BaseException:
            await _terminate_and_reap(proc)
            raise
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(finished, *tasks, return_exceptions=True)
            _close_transport(proc)

        duration_ms = (time.monotonic_ns() - start_ns) / 1_000_000.0
        result = Result(
            command=command,
            returncode=proc.returncode if proc.returncode is not None else -1,
            stdout="".join(out_chunks),
            stderr="".join(err_chunks),
            duration_ms=duration_ms,
        )
        if timeout_reason is not None:
            raise ProcessTimeoutError(
                result, f"{timeout_reason} Command: {_short_command(command)}"
            )
        return result

    async def run(self, args: Sequence[str]) -> Result:
        return await self._execute(_coerce_argv(args, "run"))

    async def shell(self, cmd: str) -> Result:
        return await self._execute(cmd)

    async def _start(self, command: str | tuple[str, ...]) -> RunningProcess:
        if self._timeout is not None or self._idle_timeout is not None:
            raise ValueError(
                "start() / start_shell() do not support timeout or idle_timeout; "
                "use run() or shell() for supervised execution."
            )
        if self._input is not None:
            raise ValueError(
                "start() / start_shell() do not support input(); "
                "use run() or shell() to pipe stdin."
            )
        fake = active_process_fake()
        if fake is not None:
            return RunningProcess(
                None, fake_result=fake.handle(_command_text(command), cmd_repr=command)
            )
        proc = await self._spawn(command, capture=False)
        return RunningProcess(proc)

    async def start(self, args: Sequence[str]) -> RunningProcess:
        return await self._start(_coerce_argv(args, "start"))

    async def start_shell(self, cmd: str) -> RunningProcess:
        return await self._start(cmd)
