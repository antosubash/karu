"""HTML error-view convention: ``errors/<status>`` then ``errors/<N>xx``.

A route group with ``error_views()`` looks in that view namespace first, then in the app's views.
"""

from __future__ import annotations

import logging
from typing import Any

from karu._internal.errors import ExpiredSignatureError, HttpError, InvalidSignatureError
from karu._internal.scope import get_attr_without_masking
from karu.i18n._translate import tr, translate_detail
from karu.web.redirect import same_origin_referer
from karu.web.request import Request
from karu.web.response import Response
from karu.web.response import html as html_response

__all__ = [
    "error_view_names",
    "render_error_view",
    "retry_url",
    "server_error_message",
    "visitor_message",
]

_logger = logging.getLogger("karu.web")

# What Karu itself says about a signed link. Nobody who follows one knows what a signature is.
_SIGNATURE_DETAILS = frozenset(
    {
        "Invalid signature.",
        "Invalid signature encoding.",
        "Missing URL signature.",
        "Malformed signature parameter.",
        "Malformed expires parameter.",
        "Duplicate signature parameter.",
        "Duplicate expires parameter.",
        "Invalid expires parameter.",
        "Signature has expired.",
        "Invalid signature or expires encoding.",
        "Invalid storage URL signature.",
        "Missing storage URL signature.",
        "Missing signature or expires parameter.",
        "Malformed signed storage query parameter.",
        "Duplicate signed storage query parameter.",
        "Storage URL signature has expired.",
    }
)


def server_error_message() -> str:
    """What an HTML page says about a failure of the app, which the visitor can't fix."""
    return tr("Something went wrong on our side. Please try again in a moment.")


def visitor_message(error: HttpError) -> str:
    """What the HTML page for ``error`` tells the visitor, translated.

    A status phrase says nothing to a visitor. An app's own message is shown as it is.
    """
    if isinstance(error, (InvalidSignatureError, ExpiredSignatureError)) and (
        error.detail in _SIGNATURE_DETAILS
    ):
        return tr("This link is invalid or has expired.")
    match error.status_code, error.detail:
        case 404, "Not Found":
            return tr("Page not found.")
        case 500, "Internal Server Error":
            return server_error_message()
        case 403, "Forbidden":
            return tr("You don't have access to this page.")
        case 409, "Conflict":
            return tr("This clashes with what is already saved, so it wasn't done.")
        case 429, "Too Many Requests":
            return tr("Too many attempts. Please wait a moment and try again.")
        case _:
            return translate_detail(error)


def retry_url(request: Request, status: int) -> str | None:
    """Where the page for an expired (419) or throttled (429) request sends the visitor.

    A page that was only read is asked for again. After a form, it is the page with the form, so
    only a ``Referer`` of this site counts: the form's own address may not answer a ``GET``.
    """
    if status not in (419, 429):
        return None
    if request.method in ("GET", "HEAD"):
        return request.full_url
    return same_origin_referer(request)


def error_view_names(status: int, namespace: str = "") -> tuple[str, ...]:
    """Template names tried, in order, for an HTML error response with ``status``."""
    names = (f"errors/{status}", f"errors/{status // 100}xx")
    return (*(f"{namespace}::{name}" for name in names), *names) if namespace else names


def render_error_view(
    request: Request, exc: BaseException, status: int, detail: str
) -> Response | None:
    """Render the first existing error template, or None to use Karu's built-in page.

    The template receives ``status``, ``message`` (the public detail), ``reason`` (the
    ``X-Karu-Reason`` code or None), ``retry_url`` (see ``retry_url()``, or None) and
    ``exception`` (``HttpError`` instances only; never an unexpected exception, so tracebacks
    and secrets cannot leak into a themed page).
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
            "retry_url": retry_url(request, status),
            "exception": exc if isinstance(exc, HttpError) else None,
        }
        try:
            return html_response(views.render(name, context), status=status)
        except Exception:
            _logger.exception("error view %r failed to render; using the built-in page", name)
            return None
    return None
