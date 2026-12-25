"""The first page of the panel."""

from __future__ import annotations

import platform

import karu
from karu.config.env import is_production_env
from karu.view import view
from karu.web import Request, Response


async def index(request: Request) -> Response:
    """Show what is running."""
    app = request.app.config.app
    return view(
        "admin::dashboard",
        {
            "app_name": app.name,
            "environment": app.env,
            "debug_in_production": app.debug and is_production_env(app.env),
            "karu_version": karu.__version__,
            "python_version": platform.python_version(),
        },
    )
