"""Per-unit single-flight OnceStore and ordered Finisher lifecycle helpers."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from karu._internal.protocols import ErrorReporterProtocol

type FinishCallback = Callable[[], Awaitable[Any] | Any]

_FINISH_EMPTY = 0
_FINISH_ACTIVE = 1
_FINISH_CLOSED = 2


class _MemoEntry:
    __slots__ = ("done", "error", "forgotten", "value")

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.done: asyncio.Future[None] = loop.create_future()
        self.value: Any = None
        self.error: BaseException | None = None
        self.forgotten: bool = False


_computing_chain: contextvars.ContextVar[tuple[_MemoEntry, ...]] = contextvars.ContextVar(
    "karu_once_computing", default=()
)


def reset_computing_chain() -> None:
    """Clear active once() cycle tracking inside an isolated background context."""
    _computing_chain.set(())


class OnceStore:
    """Per-unit single-flight memoization with direct and mutual cycle detection."""

    __slots__ = ("_values", "_waits")

    def __init__(self) -> None:
        self._values: dict[Any, _MemoEntry] | None = None
        self._waits: dict[_MemoEntry, dict[_MemoEntry, int]] | None = None

    def _cycles(self, target: _MemoEntry, chain: tuple[_MemoEntry, ...]) -> bool:
        if target in chain:
            return True
        if self._waits is None:
            return False
        stack = [target]
        seen: set[_MemoEntry] = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for waited in self._waits.get(current, ()):
                if waited in chain:
                    return True
                stack.append(waited)
        return False

    def _adjust_waits(self, chain: tuple[_MemoEntry, ...], target: _MemoEntry, delta: int) -> None:
        if not chain:
            return
        if self._waits is None:
            self._waits = {}
        for owner in chain:
            edges = self._waits.get(owner)
            if edges is None:
                if delta <= 0:
                    continue
                edges = {}
                self._waits[owner] = edges
            new_count = edges.get(target, 0) + delta
            if new_count <= 0:
                edges.pop(target, None)
                if not edges:
                    self._waits.pop(owner, None)
            else:
                edges[target] = new_count

    async def get_or_compute(
        self,
        key: Any,
        compute: Callable[[], Awaitable[Any]],
        *,
        fn_name: str = "karu.once",
    ) -> Any:
        loop = asyncio.get_running_loop()
        chain = _computing_chain.get()
        while True:
            if self._values is None:
                self._values = {}
            entry = self._values.get(key)
            if entry is None:
                entry = _MemoEntry(loop)
                self._values[key] = entry
                token = _computing_chain.set((entry, *chain))
                finished = False
                try:
                    entry.value = await compute()
                    finished = True
                    return entry.value
                except BaseException as exc:
                    entry.error = exc
                    raise
                finally:
                    _computing_chain.reset(token)
                    if not finished:
                        entry.forgotten = True
                        self._values.pop(key, None)
                    if not entry.done.done():
                        entry.done.set_result(None)

            if not entry.done.done() and self._cycles(entry, chain):
                raise RuntimeError(
                    f"{fn_name}: cyclic dependency detected while computing memoized value; "
                    "a callback cannot wait on itself directly or indirectly."
                )

            self._adjust_waits(chain, entry, 1)
            try:
                await asyncio.shield(entry.done)
            finally:
                self._adjust_waits(chain, entry, -1)

            if not entry.forgotten:
                if entry.error is not None:
                    raise entry.error
                return entry.value


@dataclass(slots=True)
class _FinishEntry:
    key: Any
    has_key: bool
    values_ctx: contextvars.Context
    fn: FinishCallback


class Finisher:
    """Ordered unit-of-work finish callbacks executing outside inner DB transactions."""

    __slots__ = ("_entries", "_keys", "_state")

    def __init__(self) -> None:
        self._state: int = _FINISH_EMPTY
        self._entries: list[_FinishEntry] = []
        self._keys: dict[Any, int] | None = None

    @property
    def is_closed(self) -> bool:
        return self._state == _FINISH_CLOSED

    def register(
        self,
        fn: FinishCallback,
        values_ctx: contextvars.Context,
    ) -> None:
        self._add(False, None, fn, values_ctx)

    def register_for(
        self,
        key: Any,
        fn: FinishCallback,
        values_ctx: contextvars.Context,
    ) -> None:
        self._add(True, key, fn, values_ctx)

    def _add(
        self,
        has_key: bool,
        key: Any,
        fn: FinishCallback,
        values_ctx: contextvars.Context,
    ) -> None:
        if self._state == _FINISH_CLOSED:
            raise RuntimeError(
                "Cannot register finish callback after unit of work has already finished."
            )
        entry = _FinishEntry(key=key, has_key=has_key, values_ctx=values_ctx, fn=fn)
        if has_key:
            if self._keys is not None and key in self._keys:
                self._entries[self._keys[key]] = entry
                return
            if self._keys is None:
                self._keys = {}
            self._keys[key] = len(self._entries)
        self._entries.append(entry)
        self._state = _FINISH_ACTIVE

    async def drain(self, reporter: ErrorReporterProtocol | None = None) -> None:
        await self._drain(close_after=False, reporter=reporter)

    async def close(self, reporter: ErrorReporterProtocol | None = None) -> None:
        await self._drain(close_after=True, reporter=reporter)

    async def _drain(
        self,
        *,
        close_after: bool,
        reporter: ErrorReporterProtocol | None,
    ) -> None:
        if close_after and self._state == _FINISH_CLOSED:
            return
        if self._state == _FINISH_EMPTY:
            if close_after:
                self._state = _FINISH_CLOSED
            return

        while self._entries:
            entry = self._entries.pop(0)
            if self._keys is not None:
                if entry.has_key:
                    self._keys.pop(entry.key, None)
                if self._keys:
                    self._keys = {k: idx - 1 for k, idx in self._keys.items()}
                else:
                    self._keys = None
            task = asyncio.create_task(
                _invoke_finish(entry.fn, reporter),
                context=entry.values_ctx,
            )
            await task

        self._state = _FINISH_CLOSED if close_after else _FINISH_EMPTY


async def _invoke_finish(
    fn: FinishCallback,
    reporter: ErrorReporterProtocol | None,
) -> None:
    try:
        result = fn()
        if inspect.isawaitable(result):
            await result
    except Exception as exc:
        if reporter is not None:
            with contextlib.suppress(Exception):
                await reporter.report(exc, phase="on_finish")
