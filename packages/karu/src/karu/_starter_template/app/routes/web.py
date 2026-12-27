"""Browser-facing web routes for {{app_name}}."""

from __future__ import annotations

from pathlib import Path

from karu.config import Config
from karu.i18n import SetLocale
from karu.inertia import InertiaMiddleware
from karu.pwa import OncePerSubmission
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.storage import mount_storage_routes
from karu.vite import build_asset_handler

from app.handlers import greetings, not_found, welcome
from app.middleware import ShareInertiaProps

_PUBLIC_ROOT = Path(__file__).resolve().parents[2] / "public"


def register(router: Router, cfg: Config) -> None:
    """Register browser-facing web routes and static Vite assets."""
    del cfg
    router.get("/build/{path:path}", build_asset_handler(_PUBLIC_ROOT)).name("build.asset")
    mount_storage_routes(router, "public")  # what disk("public").url() points to
    web_mw = (
        EncryptCookies(),
        StartSession(),
        InertiaMiddleware(render_errors=True),  # renders resources/js/pages/Error.tsx
        ShareInertiaProps(),
        SetLocale(),  # after ShareInertiaProps, which finds the signed-in user
        ValidateCSRFToken(),  # after these, so that its error page has the props and the language
        OncePerSubmission(),  # for forms that wait for a connection
    )
    router.middleware(*web_mw).group(_web_routes)


def _web_routes(router: Router) -> None:
    router.fallback(not_found.show)  # in the group, so it has the session and language
    router.get("/", welcome.index).name("home")
    router.post("/greetings", greetings.store).name("greetings.store")
