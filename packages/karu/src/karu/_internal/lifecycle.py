"""Per-unit single-flight OnceStore and ordered Finisher lifecycle helpers."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from karu._internal.protocols import ErrorReporterProtocol

type FinishCallback = Callable[[], Awaitable[Any] | Any]

_FINISH_EMPTY = 0
_FINISH_ACTIVE = 1
_FINISH_CLOSED = 2


class _MemoEntry:
    __slots__ = ("done", "forgotten", "value")

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.done: asyncio.Future[None] = loop.create_future()
        self.value: Any = None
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
                return entry.value


@dataclass(slots=True)
class _FinishEntry:
    values_ctx: contextvars.Context
    fn: FinishCallback


def leave_held_test_tx(context: contextvars.Context) -> None:
    """Take a test's transaction out of ``context`` if the current task has one open on it.

    Call it before awaiting work in ``context``: that work would wait for its turn on the
    transaction, and the task that has the turn would wait for the work.
    """
    tx_mod = sys.modules.get("karu.db.tx_context")  # Not imported: apps may have no database.
    if tx_mod is None:
        return
    entries = context.get(tx_mod._test_tx_map, ())
    if any(tx._has_turn() for _, tx in entries):
        free = tuple(entry for entry in entries if not entry[1]._has_turn())
        context.run(tx_mod._test_tx_map.set, free)


class Finisher:
    """Ordered unit-of-work finish callbacks executing outside inner DB transactions."""

    __slots__ = ("_entries", "_state")

    def __init__(self) -> None:
        self._state: int = _FINISH_EMPTY
        # In registration order; registering a key again replaces its entry in place.
        self._entries: dict[Any, _FinishEntry] | None = None

    @property
    def is_closed(self) -> bool:
        return self._state == _FINISH_CLOSED

    def close_if_empty(self) -> bool:
        """Close synchronously when no callbacks were registered; return True if now closed."""
        if self._state == _FINISH_CLOSED:
            return True
        if self._state == _FINISH_EMPTY:
            self._state = _FINISH_CLOSED
            return True
        return False

    def register(
        self,
        fn: FinishCallback,
        values_ctx: contextvars.Context,
    ) -> None:
        self._add(object(), fn, values_ctx)

    def register_for(
        self,
        key: Any,
        fn: FinishCallback,
        values_ctx: contextvars.Context,
    ) -> None:
        self._add(key, fn, values_ctx)

    def _add(
        self,
        key: Any,
        fn: FinishCallback,
        values_ctx: contextvars.Context,
    ) -> None:
        if self._state == _FINISH_CLOSED:
            raise RuntimeError(
                "Cannot register finish callback after unit of work has already finished."
            )
        if self._entries is None:
            self._entries = {}
        self._entries[key] = _FinishEntry(values_ctx=values_ctx, fn=fn)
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
        if self._state == _FINISH_EMPTY or not self._entries:
            if close_after:
                self._state = _FINISH_CLOSED
            return

        while self._entries:
            entry = self._entries.pop(next(iter(self._entries)))
            leave_held_test_tx(entry.values_ctx)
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
