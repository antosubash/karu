"""Arity-tolerant predicate calls for fakes (``lambda req: ...`` or ``lambda req, resp: ...``)."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

__all__ = ["call_predicate"]


def _accepts_two(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    positional = 0
    for param in sig.parameters.values():
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            return True
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            positional += 1
    return positional >= 2


def call_predicate(fn: Callable[..., Any], subject: Any, outcome: Any) -> bool:
    """Call ``fn(subject, outcome)``, or ``fn(subject)`` when it takes a single argument."""
    if _accepts_two(fn):
        return bool(fn(subject, outcome))
    return bool(fn(subject))
