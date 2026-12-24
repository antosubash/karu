"""Helpers for calling user callbacks that may be async or take optional arguments."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

__all__ = ["await_if_needed", "takes_positional"]


async def await_if_needed(result: Any) -> Any:
    """Return ``result``, awaited first if the callback that made it was async."""
    return await result if inspect.isawaitable(result) else result


def takes_positional(fn: Callable[..., Any], count: int, *, default: bool) -> bool:
    """Whether ``fn`` asks for at least ``count`` positional arguments (or takes ``*args``).

    Parameters with a default don't count, so an unrelated ``status=403`` is never filled in.
    ``default`` is the answer for a callable without a readable signature.
    """
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return default
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return True
    required = [
        p
        for p in params
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) and p.default is p.empty
    ]
    return len(required) >= count
