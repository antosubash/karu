"""Arity-tolerant predicate calls for fakes (``lambda req: ...`` or ``lambda req, resp: ...``)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from karu._internal.callables import accepts_positional

__all__ = ["call_predicate"]


def call_predicate(fn: Callable[..., Any], subject: Any, outcome: Any) -> bool:
    """Call ``fn(subject, outcome)``, or ``fn(subject)`` when it takes a single argument."""
    if accepts_positional(fn, 2, unknown=True):
        return bool(fn(subject, outcome))
    return bool(fn(subject))
