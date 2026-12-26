"""Warning lines for what an operator should see without setting anything up."""

from __future__ import annotations

import contextlib
import time
from typing import Any

from karu._internal.scope import current_unit

__all__ = ["LogLimit", "log_security", "log_warning"]

#: Seconds between two lines that a ``LogLimit`` lets through.
_INTERVAL = 60.0


class LogLimit:
    """Let one line a minute through, and count the ones left out.

    For a line that a stranger can cause as often as they like. One object for each kind of line.
    """

    def __init__(self) -> None:
        self._next = float("-inf")
        self._left_out = 0

    def take(self) -> int | None:
        """Return how many lines were left out since the last one, or None to leave this one out."""
        now = time.monotonic()
        if now < self._next:
            self._left_out += 1
            return None
        left_out, self._left_out = self._left_out, 0
        self._next = now + _INTERVAL
        return left_out


def log_warning(logger: Any, event: str, **fields: Any) -> None:
    """Write a warning, also to a logger of the standard library, which takes no fields."""
    with contextlib.suppress(Exception):  # a log line that fails doesn't change the answer
        try:
            logger.warning(event, **fields)
        except TypeError:  # a stdlib logger in Options(logger=...)
            logger.warning("%s %s", event, fields)


def log_security(request: Any, event: str, **fields: Any) -> None:
    """Write a warning to the app's log with the client's address and the route.

    Pass no secrets and nothing that the client typed: people type passwords into other fields.
    ``request`` may be None, for the request of the current unit of work. The request's id,
    method and path are on the line as on every other.
    """
    with contextlib.suppress(Exception):  # a log line that fails doesn't change the answer
        unit = current_unit()
        if request is None and unit is not None:
            request = unit.request
        app = getattr(request, "app", None) or getattr(unit, "app", None)
        if request is not None:
            route = request.route_name or request.route_pattern
            fields = {"client": request.ip, "route": route, **fields}
        if app is not None:
            log_warning(app.logger, event, **fields)
