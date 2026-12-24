"""Welcome, ping, static build asset, and fallback handlers for the Karu starter app."""

from __future__ import annotations

from pathlib import Path

from karu import __version__, config, inertia
from karu.i18n import SetLocale
from karu.i18n import gettext as _
from karu.vite import build_asset_handler
from karu.web import NotFoundError, Request, Response, json_response

_PUBLIC_ROOT = Path(__file__).resolve().parent.parent.parent / "public"
build_asset = build_asset_handler(_PUBLIC_ROOT)


async def index(request: Request) -> Response:
    """Render the Karu Inertia v3 Welcome page."""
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


async def ping(request: Request) -> Response:
    """Return a minimal JSON heartbeat payload."""
    del request
    return json_response({"status": "ok", "framework": "karu"})


async def not_found(request: Request) -> Response:
    """Render JSON 404 for API requests and the Inertia Error page for web routes."""
    # No route matched, so the web middleware didn't run: choose the language here.
    return await SetLocale().handle(request, _render_not_found)


async def _render_not_found(request: Request) -> Response:
    is_inertia = request.headers.get("x-inertia", "").lower() == "true"
    accept = request.headers.get("accept", "").lower()
    if request.path.startswith("/api/") or (not is_inertia and "application/json" in accept):
        raise NotFoundError()
    return await inertia.render(
        "Error",
        {"status": 404, "message": _("Page not found.")},
        request=request,
        status=404,
    )
