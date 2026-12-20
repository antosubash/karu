"""Web and API route registrations for {{app_name}}."""

from __future__ import annotations

from karu.config import Config
from karu.inertia import InertiaMiddleware
from karu.routing import Router

from app.handlers import welcome


def web(router: Router, cfg: Config) -> None:
    """Register browser-facing web routes and static Vite assets."""
    del cfg
    router.get("/build/{path...}", welcome.build_asset).name("build.asset")
    router.middleware(InertiaMiddleware()).group(_web_routes)


def _web_routes(router: Router) -> None:
    router.get("/", welcome.index).name("home")


def api(router: Router, cfg: Config) -> None:
    """Register JSON API routes (mounted under /api)."""
    del cfg
    router.get("/ping", welcome.ping).name("api.ping")
