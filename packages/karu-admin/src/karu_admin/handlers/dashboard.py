"""The first page of the panel."""

from __future__ import annotations

import platform

import karu
from karu import services_of
from karu.auth import allows
from karu.config.env import is_production_env
from karu.web import Request, Response

from karu_admin.attention import find_problems
from karu_admin.pages import page
from karu_admin.settings import Settings


async def index(request: Request) -> Response:
    """Show what is running, and to operators what needs them."""
    app = request.app.config.app
    can_operate = await allows(services_of(Settings).can_operate)
    return await page(
        "dashboard",
        {
            "problems": await find_problems() if can_operate else [],
            "app_name": app.name,
            "environment": app.env,
            "debug_in_production": app.debug and is_production_env(app.env),
            "karu_version": karu.__version__,
            "python_version": platform.python_version(),
        },
    )
