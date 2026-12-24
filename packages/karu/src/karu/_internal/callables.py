"""Inspect functions that an app hands to Karu."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

__all__ = ["accepts_positional", "callable_name"]


def callable_name(fn: Any) -> str:
    """Return a readable name for ``fn``, which may be a function, a partial or an instance."""
    name = getattr(fn, "__qualname__", None) or getattr(fn, "__name__", None)
    return str(name or type(fn).__qualname__)


def accepts_positional(fn: Callable[..., Any], count: int, *, unknown: bool) -> bool:
    """Whether ``fn`` can be called with ``count`` positional arguments.

    ``unknown`` is the answer for a callable without a signature, such as some C functions.
    """
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return unknown
    if any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params):
        return True
    positional = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    return sum(p.kind in positional for p in params) >= count
