"""Structured concurrency helpers with per-task database transaction isolation."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import sys
from collections.abc import Awaitable, Callable, Generator, Iterable
from typing import Any, Self

from karu._internal.scope import require_app, without_transaction

type TaskFn = Callable[[], Awaitable[Any] | Any]

__all__ = [
    "Group",
    "TaskFn",
    "both",
    "each",
    "first",
    "go",
    "map",
    "run",
    "sleep",
    "timeout",
]


@contextlib.contextmanager
def _clear_tx_state() -> Generator[None]:
    """Clear _tx_scope, _db_tx_map, and _test_tx_map without importing sqlalchemy."""
    with without_transaction():
        tx_mod = sys.modules.get("karu.db.tx_context")
        if tx_mod is None:
            yield
            return
        tokens: list[tuple[Any, Any]] = []
        for name in ("_db_tx_map", "_test_tx_map"):
            var = getattr(tx_mod, name, None)
            if var is not None:
                tokens.append((var, var.set(())))
        try:
            yield
        finally:
            for var, tok in reversed(tokens):
                var.reset(tok)


async def _invoke_isolated(fn: Callable[[], Awaitable[Any] | Any]) -> Any:
    """Invoke fn with caller's UnitScope/clock/log attrs preserved and DB tx state cleared."""
    with _clear_tx_state():
        result = fn()
        if inspect.isawaitable(result):
            return await result
        return result


def _validate_concurrency(concurrency: int) -> int:
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
        raise ValueError("concurrency must be an integer >= 1.")
    return concurrency


async def run(*fns: TaskFn) -> list[Any]:
    """Run callables concurrently inside a TaskGroup and return results in input order."""
    if not fns:
        return []
    tasks: list[asyncio.Task[Any]] = []
    async with asyncio.TaskGroup() as tg:
        for fn in fns:
            tasks.append(tg.create_task(_invoke_isolated(fn)))
    return [task.result() for task in tasks]


async def both[T1, T2](
    fn1: Callable[[], Awaitable[T1] | T1],
    fn2: Callable[[], Awaitable[T2] | T2],
) -> tuple[T1, T2]:
    """Run two callables concurrently and return their results as a 2-tuple."""
    r1, r2 = await run(fn1, fn2)
    return r1, r2


class Group:
    """Collects callables and runs them concurrently inside a TaskGroup on wait()."""

    def __init__(self) -> None:
        self._fns: list[TaskFn] = []
        self._results: list[Any] = []

    def add(self, fn: TaskFn) -> Self:
        """Queue a callable for concurrent execution."""
        self._fns.append(fn)
        return self

    async def wait(self) -> list[Any]:
        """Run all queued callables concurrently and return their results in order."""
        if not self._fns:
            return list(self._results)
        pending = tuple(self._fns)
        self._fns.clear()
        self._results = await run(*pending)
        return list(self._results)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is None and self._fns:
            await self.wait()


async def map[T, R](
    items: Iterable[T],
    fn: Callable[[T], Awaitable[R] | R],
    *,
    concurrency: int = 10,
) -> list[R]:
    """Map fn over items with bounded concurrency, preserving input order."""
    limit = _validate_concurrency(concurrency)
    item_list = list(items)
    if not item_list:
        return []
    semaphore = asyncio.Semaphore(limit)

    async def _worker(item: T) -> R:
        async with semaphore:
            return await _invoke_isolated(lambda: fn(item))

    tasks: list[asyncio.Task[R]] = []
    async with asyncio.TaskGroup() as tg:
        for item in item_list:
            tasks.append(tg.create_task(_worker(item)))
    return [task.result() for task in tasks]


async def each[T](
    items: Iterable[T],
    fn: Callable[[T], Awaitable[Any] | Any],
    *,
    concurrency: int = 10,
) -> None:
    """Execute fn for each item with bounded concurrency, discarding results."""
    await map(items, fn, concurrency=concurrency)


async def first(*fns: TaskFn) -> Any:
    """Race callables concurrently, returning the first success and cancelling the rest."""
    if not fns:
        raise ValueError("task.first() requires at least one callable.")
    tasks = [asyncio.create_task(_invoke_isolated(fn)) for fn in fns]
    pending: set[asyncio.Task[Any]] = set(tasks)
    errors: list[BaseException] = []
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            winner_found = False
            winner_result: Any = None
            for finished in done:
                if finished.cancelled():
                    continue
                exc = finished.exception()
                if exc is not None:
                    errors.append(exc)
                elif not winner_found:
                    winner_found = True
                    winner_result = finished.result()
            if winner_found:
                return winner_result
        exceptions = [exc for exc in errors if isinstance(exc, Exception)]
        if exceptions:
            raise ExceptionGroup("All tasks in task.first() failed.", exceptions)
        if errors:
            raise BaseExceptionGroup("All tasks in task.first() failed.", errors)
        raise RuntimeError("No task in task.first() produced a result.")
    finally:
        unfinished = [task for task in tasks if not task.done()]
        for task in unfinished:
            task.cancel()
        if unfinished:
            await asyncio.gather(*unfinished, return_exceptions=True)


async def timeout[T](seconds: float, fn: Callable[[], Awaitable[T] | T]) -> T:
    """Run fn inside an asyncio.timeout context with isolated transaction state."""
    async with asyncio.timeout(seconds):
        return await _invoke_isolated(fn)


async def sleep(seconds: float) -> None:
    """Yield control for the given number of seconds."""
    await asyncio.sleep(seconds)


def go(fn: TaskFn) -> None:
    """Schedule a tracked background task on the active application."""
    require_app("karu.task.go").background(fn)
