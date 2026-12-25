"""HTML error-view convention: ``errors/<status>`` then ``errors/<N>xx``.

A route group with ``error_views()`` looks in that view namespace first, then in the app's views.
"""

from __future__ import annotations

import logging
from typing import Any

from karu._internal.errors import HttpError
from karu._internal.scope import get_attr_without_masking
from karu.web.request import Request
from karu.web.response import Response
from karu.web.response import html as html_response

__all__ = ["error_view_names", "render_error_view"]

_logger = logging.getLogger("karu.web")


def error_view_names(status: int, namespace: str = "") -> tuple[str, ...]:
    """Template names tried, in order, for an HTML error response with ``status``."""
    names = (f"errors/{status}", f"errors/{status // 100}xx")
    return (*(f"{namespace}::{name}" for name in names), *names) if namespace else names


def render_error_view(
    request: Request, exc: BaseException, status: int, detail: str
) -> Response | None:
    """Render the first existing error template, or None to use Karu's built-in page.

    The template receives ``status``, ``message`` (the public detail), ``reason`` (the
    ``X-Karu-Reason`` code or None) and ``exception`` (``HttpError`` instances only; never
    an unexpected exception, so tracebacks and secrets cannot leak into a themed page).
    """
    app = request.app
    if app is None:
        return None
    try:
        views: Any = get_attr_without_masking(app, "views")
    except Exception:  # an app without a view engine renders the built-in page
        return None
    exists = getattr(views, "exists", None)
    if not callable(exists):
        return None
    for name in error_view_names(status, request.error_views):
        if not exists(name):
            continue
        context = {
            "status": status,
            "message": detail,
            "reason": request.reason,
            "exception": exc if isinstance(exc, HttpError) else None,
        }
        try:
            return html_response(views.render(name, context), status=status)
        except Exception:
            _logger.exception("error view %r failed to render; using the built-in page", name)
            return None
    return None
