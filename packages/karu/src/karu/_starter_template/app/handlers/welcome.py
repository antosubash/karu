"""Welcome, ping, and static Vite build asset handlers for {{app_name}}."""

from __future__ import annotations

from pathlib import Path

from karu import __version__, config, inertia
from karu.i18n import gettext as _
from karu.vite import build_asset_handler
from karu.web import NotFoundError, Request, Response, json_response

_PUBLIC_ROOT = Path(__file__).resolve().parent.parent.parent / "public"
build_asset = build_asset_handler(_PUBLIC_ROOT)


async def index(request: Request) -> Response:
    """Render the Inertia v3 Welcome page."""
    cfg = config.current()
    return await inertia.render(
        "Welcome",
        {
            "app_name": cfg.app.name,
            "app_env": cfg.app.env,
            "version": __version__,
        },
        request=request,
    )


async def not_found(request: Request) -> Response:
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


async def ping(request: Request) -> Response:
    """Return a minimal JSON heartbeat payload."""
    del request
    return json_response({"status": "ok", "framework": "karu"})
