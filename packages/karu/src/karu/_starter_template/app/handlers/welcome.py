"""Welcome, ping, and static Vite build asset handlers for {{app_name}}."""

from __future__ import annotations

from pathlib import Path

from karu import __version__, config, inertia
from karu.vite import build_asset_handler
from karu.web import Request, Response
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


async def ping(r: Request) -> Response:
    """Return a minimal JSON heartbeat payload."""
    del r
    return json_response({"status": "ok", "framework": "karu"})
