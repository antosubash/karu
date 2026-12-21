"""Welcome, ping, and static Vite build asset handlers for {{app_name}}."""

from __future__ import annotations

from pathlib import Path

from karu import __version__, config, inertia
from karu.vite import build_asset_handler
from karu.web import Request, Response, redirect
from karu.web import json as json_response

_PUBLIC_ROOT = Path(__file__).resolve().parent.parent.parent / "public"
build_asset = build_asset_handler(_PUBLIC_ROOT)


async def index(r: Request) -> Response:
    """Render the Inertia v3 Welcome page."""
    cfg = config.current()
    return await inertia.render(
        "Welcome",
        {
            "app_name": cfg.app.name,
            "app_env": cfg.app.env,
            "version": __version__,
        },
        r=r,
    )


async def greet(r: Request) -> Response:
    """A CSRF-protected form post that flashes a message and redirects back (303)."""
    inertia.flash("status", "Hello from Karu!", r=r)
    return redirect("/", status=303)


async def not_found(r: Request) -> Response:
    """JSON 404 for API/JSON requests, the Inertia Error page for browser routes."""
    is_inertia = r.headers.get("x-inertia", "").lower() == "true"
    accept = r.headers.get("accept", "").lower()
    if r.path.startswith("/api/") or (not is_inertia and "application/json" in accept):
        return json_response({"message": "Not Found"}, status=404)
    return await inertia.render(
        "Error", {"status": 404, "message": "Page not found."}, r=r, status=404
    )


async def ping(r: Request) -> Response:
    """Return a minimal JSON heartbeat payload."""
    del r
    return json_response({"status": "ok", "framework": "karu"})
