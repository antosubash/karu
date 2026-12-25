"""The welcome page of {{app_name}}."""

from __future__ import annotations

from karu import __version__, config, inertia
from karu.web import Request, Response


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
