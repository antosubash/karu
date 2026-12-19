"""Per-unit single-flight async memoization decorators."""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import Any

from karu._internal.scope import require_unit

__all__ = ["once", "once_for"]


def once[R](fn: Callable[[], Awaitable[R]]) -> Callable[[], Awaitable[R]]:
    """Memoize an async zero-arg callable once per active UnitScope (single-flight)."""
    key = object()
    fn_name = getattr(fn, "__qualname__", getattr(fn, "__name__", "karu.once"))

    @functools.wraps(fn)
    async def _wrapper() -> R:
        unit = require_unit("karu.once")
        result: R = await unit.ensure_once().get_or_compute(key, fn, fn_name=fn_name)
        return result

    return _wrapper


def once_for[K, R](fn: Callable[[K], Awaitable[R]]) -> Callable[[K], Awaitable[R]]:
    """Memoize an async one-arg callable per (wrapper, key) inside the active UnitScope."""
    token = object()
    fn_name = getattr(fn, "__qualname__", getattr(fn, "__name__", "karu.once_for"))

    @functools.wraps(fn)
    async def _wrapper(key: K) -> R:
        unit = require_unit("karu.once_for")

        async def _compute() -> R:
            return await fn(key)

        cache_key: tuple[object, Any] = (token, key)
        result: R = await unit.ensure_once().get_or_compute(cache_key, _compute, fn_name=fn_name)
        return result

    return _wrapper
