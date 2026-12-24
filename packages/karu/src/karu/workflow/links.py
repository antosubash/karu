"""Signed links that resume a waiting workflow run with a fixed value."""

from __future__ import annotations

from html import escape
from typing import Any

from karu._internal.errors import HttpError, InvalidSignatureError, NotFoundError
from karu.i18n._translate import current_locale, tr
from karu.web.request import Request
from karu.web.response import Response
from karu.web.response import html as html_response
from karu.workflow.types import InvalidClaimTokenError, WorkflowNotFoundError

__all__ = ["RESUME_ROUTE", "resume_routes"]

RESUME_ROUTE = "workflow.resume"

# The address itself allows resuming the run, so keep it out of caches, search engines and the
# Referer header.
_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow",
}


def _page(title: str, body: str, *, status: int = 200) -> Response:
    return html_response(
        f'<!doctype html><html lang="{current_locale()}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title></head><body><main><h1>{escape(title)}</h1>{body}</main>"
        "</body></html>",
        status=status,
        headers=_HEADERS,
    )


def _http_error(exc: Exception) -> HttpError:
    if isinstance(exc, InvalidClaimTokenError):
        return InvalidSignatureError("This link is invalid or has expired.")
    return NotFoundError("This link no longer works: its workflow has ended.")


def _token(request: Request) -> str:
    return request.query_params.get("token", "")


async def _confirm(request: Request) -> Response:
    """Ask before resuming: mail scanners and link previews open links on their own."""
    try:
        link = await request.app.workflows.check_resume_link(_token(request))
    except (InvalidClaimTokenError, WorkflowNotFoundError) as exc:
        raise _http_error(exc) from exc
    # Only needed when the route sits behind ValidateCSRFToken.
    csrf = "" if request.session is None else escape(request.session.token())
    hidden = f'<input type="hidden" name="_token" value="{csrf}">' if csrf else ""
    button = f'<button type="submit">{escape(link.label)}</button>'
    return _page(
        link.label,
        f'<p>{escape(tr("Please confirm."))}</p><form method="post">{hidden}{button}</form>',
    )


async def _resume(request: Request) -> Response:
    try:
        await request.app.workflows.resume_with_link(_token(request))
    except (InvalidClaimTokenError, WorkflowNotFoundError) as exc:
        raise _http_error(exc) from exc
    thanks = tr("Your response was sent. If this was already decided, the first answer counts.")
    return _page(
        tr("Thank you"),
        f"<p>{escape(thanks)}</p>",
        status=202,
    )


def resume_routes(r: Any, *, path: str = "/workflows/resume") -> None:
    """Add the route that ``ctx.resume_url()`` links to; call it from your routes function.

    ``GET`` shows a confirmation page and only ``POST`` resumes the run.
    """
    # The token goes in the query: logs and error reports contain the path of a request.
    uri = path.rstrip("/") or "/"
    # Set directly: name() would add the prefix of a named group, and resume_url() needs this name.
    r.get(uri, _confirm).route_name = RESUME_ROUTE
    r.post(uri, _resume)
