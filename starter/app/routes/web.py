"""Browser-facing web routes for the Karu starter application."""

from __future__ import annotations

from app.handlers import chat, conversations, notes, welcome
from karu.config import Config
from karu.inertia import InertiaMiddleware
from karu.rate import Throttle
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken


def register(router: Router, cfg: Config) -> None:
    """Register browser-facing web routes and static Vite asset serving."""
    del cfg
    router.get("/build/{path:path}", welcome.build_asset).name("build.asset")
    web_mw = (
        EncryptCookies(),
        StartSession(),
        InertiaMiddleware(render_errors=True),
        ValidateCSRFToken(),
    )
    router.middleware(*web_mw).group(_inertia_routes)
    router.fallback(welcome.not_found)


def _inertia_routes(router: Router) -> None:
    router.get("/", welcome.index).name("home")
    router.get("/notes", notes.index).name("notes.index")
    router.post("/notes", notes.store).name("notes.store")
    router.get("/chat", chat.index).name("chat.index")
    router.post("/chat", chat.store).name("chat.store").middleware(Throttle(20, prefix="chat"))
    router.post("/conversations", conversations.store).name("conversations.store")
