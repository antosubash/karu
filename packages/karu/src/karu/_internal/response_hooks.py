"""Changes to make to a request's response, whichever layer ends up producing it.

Middleware sees an error as an exception, so what it does after ``await next(request)`` is
skipped. A hook queued on the ``UnitScope`` runs on the final response, error pages included.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from karu._internal.scope import UnitScope

__all__ = ["add_response_hook", "apply_response_hooks"]

_KEY = "karu.response_hooks"


def add_response_hook(unit: UnitScope, hook: Callable[[Any], Any]) -> None:
    """Queue ``hook(response) -> response`` to run just before the response is sent."""
    unit.set_extra(_KEY, (*(unit.get_extra(_KEY) or ()), hook))


def apply_response_hooks[ResponseT](unit: UnitScope, response: ResponseT) -> ResponseT:
    for hook in unit.get_extra(_KEY) or ():
        response = hook(response)
    return response
