"""Web and API route registrations for {{app_name}}."""

from __future__ import annotations

from karu.config import Config
from karu.inertia import InertiaMiddleware
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken

from app.handlers import welcome
from app.middleware import ShareInertiaProps


def web(router: Router, cfg: Config) -> None:
    """Register browser-facing web routes and static Vite assets."""
    del cfg
    router.get("/build/{path...}", welcome.build_asset).name("build.asset")
    web_mw = (
        EncryptCookies(),
        StartSession(),
        InertiaMiddleware(render_errors=True),  # renders resources/js/pages/Error.tsx
        ValidateCSRFToken(),
        ShareInertiaProps(),
    )
    router.middleware(*web_mw).group(_web_routes)
    router.fallback(welcome.not_found)


def _web_routes(router: Router) -> None:
    router.get("/", welcome.index).name("home")
    router.post("/greet", welcome.greet).name("greet")


def api(router: Router, cfg: Config) -> None:
    """Register JSON API routes (mounted under /api)."""
    del cfg
    router.get("/ping", welcome.ping).name("api.ping")
