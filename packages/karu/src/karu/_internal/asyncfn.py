"""Async helpers: registration-time ``async`` checks and task cancellation."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
from typing import Any

__all__ = ["cancel_task", "guard_lambda", "require_async_callable"]


async def cancel_task(task: asyncio.Task[Any]) -> None:
    """Cancel ``task`` unless it already finished, and wait until it has stopped."""
    if not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


def _is_plain_sync(fn: Any) -> bool:
    """True only when ``fn`` is definitely a synchronous function (never a guess about objects)."""
    while isinstance(fn, functools.partial):
        fn = fn.func
    if inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn):
        return False
    if inspect.isfunction(fn) or inspect.ismethod(fn):
        # ``lambda r: coro(r)`` returns an awaitable and is fine; we cannot see that statically,
        # so lambdas are only rejected when their code cannot possibly return a call result.
        return getattr(fn, "__name__", "") != "<lambda>"
    return False


def require_async_callable(fn: Any, *, kind: str, where: str) -> None:
    """Raise ``TypeError`` at registration when ``fn`` is a plain ``def`` (not ``async def``)."""
    if _is_plain_sync(fn):
        name = getattr(fn, "__qualname__", repr(fn))
        raise TypeError(
            f"{kind} {name!r} registered for {where} must be `async def` "
            f"(Karu awaits {kind}s; a plain function would fail on every request)."
        )


def guard_lambda(fn: Any, *, kind: str) -> Any:
    """Wrap a ``lambda`` so a non-awaitable result fails with an actionable message."""
    if getattr(fn, "__name__", "") != "<lambda>" or inspect.iscoroutinefunction(fn):
        return fn

    @functools.wraps(fn)
    async def _checked(*args: Any) -> Any:
        result = fn(*args)
        if not inspect.isawaitable(result):
            raise TypeError(
                f"{kind} lambda returned {type(result).__name__}, not an awaitable; "
                f"use `async def` (Karu awaits {kind}s)."
            )
        return await result

    return _checked
