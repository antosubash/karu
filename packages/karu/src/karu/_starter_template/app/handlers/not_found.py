"""The page for addresses that no route answers."""

from __future__ import annotations

from karu import inertia
from karu.i18n import gettext as _
from karu.web import NotFoundError, Request, Response


async def show(request: Request) -> Response:
    """JSON 404 for API/JSON requests, the Inertia Error page for browser routes."""
    accept = request.headers.get("accept", "").lower()
    wants_json = "application/json" in accept and not request.is_inertia
    if request.path.startswith("/api/") or wants_json:
        raise NotFoundError()
    # The fallback runs outside the web middleware, so ShareInertiaProps has not set `auth`.
    return await inertia.render(
        "Error",
        {"status": 404, "message": _("Page not found."), "auth": {"user": None}},
        request=request,
        status=404,
    )
