"""Warning lines for what an operator should see without setting anything up."""

from __future__ import annotations

import contextlib
from typing import Any

from karu._internal.scope import current_unit

__all__ = ["log_security"]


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
        if app is None:
            return
        try:
            app.logger.warning(event, **fields)
        except TypeError:  # a stdlib logger in Options(logger=...) takes no fields
            app.logger.warning("%s %s", event, fields)
