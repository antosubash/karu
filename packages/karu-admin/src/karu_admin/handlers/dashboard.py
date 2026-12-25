"""The first page of the panel."""

from __future__ import annotations

import platform

import karu
from karu.config.env import is_production_env
from karu.web import Request, Response

from karu_admin.pages import page


async def index(request: Request) -> Response:
    """Show what is running."""
    app = request.app.config.app
    return await page(
        "dashboard",
        {
            "app_name": app.name,
            "environment": app.env,
            "debug_in_production": app.debug and is_production_env(app.env),
            "karu_version": karu.__version__,
            "python_version": platform.python_version(),
        },
    )
