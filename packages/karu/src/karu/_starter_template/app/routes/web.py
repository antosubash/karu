"""Browser-facing web routes for {{app_name}}."""

from __future__ import annotations

from karu.config import Config
from karu.i18n import SetLocale
from karu.inertia import InertiaMiddleware
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken

from app.handlers import greetings, welcome
from app.middleware import ShareInertiaProps


def register(router: Router, cfg: Config) -> None:
    """Register browser-facing web routes and static Vite assets."""
    del cfg
    router.get("/build/{path:path}", welcome.build_asset).name("build.asset")
    web_mw = (
        EncryptCookies(),
        StartSession(),
        InertiaMiddleware(render_errors=True),  # renders resources/js/pages/Error.tsx
        ShareInertiaProps(),
        SetLocale(),  # after ShareInertiaProps, which finds the signed-in user
        ValidateCSRFToken(),  # last, so that its error page has the props and the language
    )
    router.middleware(*web_mw).group(_web_routes)
    router.fallback(welcome.not_found)


def _web_routes(router: Router) -> None:
    router.get("/", welcome.index).name("home")
    router.post("/greetings", greetings.store).name("greetings.store")
