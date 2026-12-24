"""Inertia v3 prop wrappers and big-integer serialization helpers."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from karu import dates
from karu._internal.json import prepare_for_json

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
class OptionalProp:
    """Prop left out of full visits and evaluated on partial reloads that want it."""

    fn: Callable[[], Any]


LazyProp = OptionalProp  # the name older Inertia versions use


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
    """Infinite-scroll prop: a paginator, or a callable returning one."""

    value: Any
    wrapper: str = "data"
    page_name: str | None = None
    current_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class OnceProp:
    """Prop cached client-side across visits until invalidated or expired."""

    fn: Callable[[], Any]
    key: str | None = None
    expires: datetime | timedelta | int | float | None = None
    fresh: bool = False


def optional(fn: Callable[[], Any]) -> OptionalProp:
    """Wrap a callable as an optional Inertia prop."""
    if not callable(fn):
        raise TypeError("inertia.optional() expects a callable.")
    return OptionalProp(fn=fn)


lazy = optional  # the name older Inertia versions use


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
    page_name: str | None = None,
    current_cursor: str | None = None,
) -> ScrollProp:
    """Wrap a paginator (or a callable returning one) as an infinite-scroll prop.

    ``page_name`` is the query parameter the client asks for the next page with. It defaults to
    ``cursor`` for a ``CursorPaginator`` and to ``page`` for the offset paginators.
    ``current_cursor`` applies to a ``CursorPaginator`` only.
    """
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
    """Return ``obj`` as plain JSON data with ints beyond JS_MAX_SAFE_INT as strings.

    Models, dataclasses and paginators are converted first, so their ints are covered too.
    """
    return _stringify_big_ints(prepare_for_json(obj))


def _stringify_big_ints(data: Any) -> Any:
    if type(data) is int:  # not bool
        return str(data) if abs(data) > JS_MAX_SAFE_INT else data
    if isinstance(data, dict):
        return {key: _stringify_big_ints(val) for key, val in data.items()}
    if isinstance(data, list):
        return [_stringify_big_ints(item) for item in data]
    return data
