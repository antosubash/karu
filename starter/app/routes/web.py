"""Browser-facing web routes for the Karu starter application."""

from __future__ import annotations

from pathlib import Path

from app.handlers import chat, conversations, locale, not_found, notes, welcome
from karu.config import Config
from karu.i18n import SetLocale
from karu.inertia import InertiaMiddleware
from karu.pwa import OncePerSubmission
from karu.rate import Throttle
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.storage import mount_storage_routes
from karu.vite import build_asset_handler

_PUBLIC_ROOT = Path(__file__).resolve().parents[2] / "public"


def register(router: Router, cfg: Config) -> None:
    """Register browser-facing web routes and static Vite asset serving."""
    del cfg
    router.get("/build/{path:path}", build_asset_handler(_PUBLIC_ROOT)).name("build.asset")
    mount_storage_routes(router, "public")  # what disk("public").url() points to
    web_mw = (
        EncryptCookies(),
        StartSession(),
        InertiaMiddleware(render_errors=True),
        SetLocale(),
        ValidateCSRFToken(),
        OncePerSubmission(),  # for notes that wait for a connection
    )
    router.middleware(*web_mw).group(_inertia_routes)


def _inertia_routes(router: Router) -> None:
    router.fallback(not_found.show)  # in the group, so it has the session and language
    router.get("/", welcome.index).name("home")
    router.get("/notes", notes.index).name("notes.index")
    router.post("/notes", notes.store).name("notes.store").middleware(Throttle(30, prefix="notes"))
    router.post("/locale", locale.update).name("locale.update")
    router.get("/chat", chat.index).name("chat.index")
    router.post("/chat", chat.store).name("chat.store").middleware(Throttle(20, prefix="chat"))
    router.post("/conversations", conversations.store).name("conversations.store").middleware(
        Throttle(20, prefix="conversations")
    )
