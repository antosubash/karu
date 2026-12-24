"""Helpers for calling user callbacks that may be async or take optional arguments."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

__all__ = ["await_if_needed", "call_with_accepted", "callable_name", "takes_positional"]


async def await_if_needed(result: Any) -> Any:
    """Return ``result``, awaited first if the callback that made it was async."""
    return await result if inspect.isawaitable(result) else result


def callable_name(fn: Any) -> str:
    """Return a readable name for ``fn``, which may be a function, a partial or an instance."""
    name = getattr(fn, "__qualname__", None) or getattr(fn, "__name__", None)
    return str(name or type(fn).__qualname__)


def call_with_accepted(fn: Callable[..., Any], *args: Any) -> Any:
    """Call ``fn`` with as many of ``args`` as it has positional parameters for."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return fn(*args)
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return fn(*args)
    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return fn(*args[: len(positional)])


def takes_positional(
    fn: Callable[..., Any], count: int, *, default: bool, optional: bool = False
) -> bool:
    """Whether ``fn`` asks for at least ``count`` positional arguments (or takes ``*args``).

    Parameters with a default count only with ``optional=True``, so an unrelated ``status=403`` is
    never filled in. ``default`` is the answer for a callable without a readable signature.
    """
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return default
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return True
    wanted = [
        p
        for p in params
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        and (optional or p.default is p.empty)
    ]
    return len(wanted) >= count
