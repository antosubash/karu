"""Inertia v3 prop wrappers and big-integer serialization helpers."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from karu import dates

__all__ = [
    "JS_MAX_SAFE_INT",
    "AlwaysProp",
    "DeferProp",
    "LazyProp",
    "MergeProp",
    "OnceProp",
    "OptionalProp",
    "ScrollProp",
    "always",
    "deep_merge",
    "defer",
    "eval_prop_value",
    "lazy",
    "merge",
    "once",
    "optional",
    "preserve_big_integers",
    "resolve_expires_ms",
    "scroll",
]

JS_MAX_SAFE_INT = 9_007_199_254_740_991


@dataclass(frozen=True, slots=True)
class LazyProp:
    """Prop excluded on initial visit and evaluated on partial reloads requesting it."""

    fn: Callable[[], Any]


@dataclass(frozen=True, slots=True)
class OptionalProp:
    """Inertia v3 optional prop excluded on initial visit and evaluated on partial reload."""

    fn: Callable[[], Any]


@dataclass(frozen=True, slots=True)
class AlwaysProp:
    """Prop always included on both initial and partial visits."""

    value: Any


@dataclass(frozen=True, slots=True)
class DeferProp:
    """Prop excluded on initial visit, advertised under deferredProps[group]."""

    fn: Callable[[], Any]
    group: str = "default"


@dataclass(frozen=True, slots=True)
class MergeProp:
    """Prop merged client-side on partial reloads unless listed in X-Inertia-Reset."""

    value: Any
    deep: bool = False


@dataclass(frozen=True, slots=True)
class ScrollProp:
    """Infinite-scroll prop carrying a CursorPaginator or plain value plus scroll metadata."""

    value: Any
    wrapper: str = "data"
    page_name: str = "cursor"
    current_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class OnceProp:
    """Prop cached client-side across visits until invalidated or expired."""

    fn: Callable[[], Any]
    key: str | None = None
    expires: datetime | timedelta | int | float | None = None
    fresh: bool = False


def lazy(fn: Callable[[], Any]) -> LazyProp:
    """Wrap a callable as a lazy Inertia prop."""
    if not callable(fn):
        raise TypeError("inertia.lazy() expects a callable.")
    return LazyProp(fn=fn)


def optional(fn: Callable[[], Any]) -> OptionalProp:
    """Wrap a callable as an optional Inertia prop."""
    if not callable(fn):
        raise TypeError("inertia.optional() expects a callable.")
    return OptionalProp(fn=fn)


def always(value: Any) -> AlwaysProp:
    """Wrap a value or callable so it is always included in every Inertia visit."""
    return AlwaysProp(value=value)


def defer(fn: Callable[[], Any], group: str = "default") -> DeferProp:
    """Wrap a callable as a deferred Inertia prop in the named group."""
    if not callable(fn):
        raise TypeError("inertia.defer() expects a callable.")
    return DeferProp(fn=fn, group=group)


def merge(value: Any, *, deep: bool = False) -> MergeProp:
    """Wrap a value or callable to be merged client-side on partial reloads."""
    return MergeProp(value=value, deep=deep)


def deep_merge(value: Any) -> MergeProp:
    """Wrap a value or callable to be deep-merged client-side on partial reloads."""
    return MergeProp(value=value, deep=True)


def scroll(
    value: Any,
    *,
    wrapper: str = "data",
    page_name: str = "cursor",
    current_cursor: str | None = None,
) -> ScrollProp:
    """Wrap a CursorPaginator (or callable/dict) as an Inertia v3 infinite-scroll prop."""
    return ScrollProp(
        value=value,
        wrapper=wrapper,
        page_name=page_name,
        current_cursor=current_cursor,
    )


def once(
    fn: Callable[[], Any],
    *,
    key: str | None = None,
    expires: datetime | timedelta | int | float | None = None,
    fresh: bool = False,
) -> OnceProp:
    """Wrap a callable as an Inertia v3 once prop with optional cache key and expiry.

    ``fresh=True`` sends the value even if the browser says it has it.
    """
    if not callable(fn):
        raise TypeError("inertia.once() expects a callable.")
    return OnceProp(fn=fn, key=key, expires=expires, fresh=fresh)


async def eval_prop_value(value: Any) -> Any:
    """Evaluate a prop value, invoking callables and awaiting awaitables."""
    result = value() if callable(value) else value
    if inspect.isawaitable(result):
        return await result
    return result


def resolve_expires_ms(
    expires: datetime | timedelta | int | float | None,
) -> int | None:
    """Convert an OnceProp expiry into an epoch millisecond timestamp."""
    if expires is None:
        return None
    if isinstance(expires, datetime):
        return int(expires.timestamp() * 1000)
    if isinstance(expires, timedelta):
        return int((dates.now().timestamp() + expires.total_seconds()) * 1000)
    if isinstance(expires, bool):
        raise TypeError("OnceProp expires must not be a bool.")
    return int(expires)


def preserve_big_integers(obj: Any) -> Any:
    """Recursively stringify exact ints (not bools) exceeding JS MAX_SAFE_INTEGER."""
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, int) and type(obj) is int:
        if abs(obj) > JS_MAX_SAFE_INT:
            return str(obj)
        return obj
    if isinstance(obj, dict):
        return {k: preserve_big_integers(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [preserve_big_integers(item) for item in obj]
    if isinstance(obj, tuple):
        return [preserve_big_integers(item) for item in obj]
    return obj
