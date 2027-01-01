"""JSON API routes for the Karu starter application, mounted under /api."""

from __future__ import annotations

from operator import attrgetter

from app.handlers import (
    api_csrf_tokens,
    api_current_users,
    api_notes,
    api_registrations,
    api_sessions,
    ping,
)
from karu.auth import Authenticate
from karu.config import Config
from karu.i18n import SetLocale
from karu.rate import Throttle
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken


def register(router: Router, cfg: Config) -> None:
    """Register stateless JSON routes and session authentication."""
    del cfg
    router.get("/ping", ping.show).name("api.ping")
    router.get("/notes", api_notes.index).name("api.notes.index")
    router.get("/notes/{note}", api_notes.show).name("api.notes.show")
    router.post("/notes", api_notes.store).name("api.notes.store").middleware(
        Throttle(30, prefix="notes")
    )

    auth_mw = (EncryptCookies(), StartSession(), SetLocale(), ValidateCSRFToken())
    router.prefix("/auth").middleware(*auth_mw).group(_auth_routes)


def _auth_routes(router: Router) -> None:
    router.get("/csrf", api_csrf_tokens.show).name("api.auth.csrf")
    router.post("/register", api_registrations.store).name("api.auth.register").middleware(
        Throttle(10, 60, prefix="register", key_fn=attrgetter("ip_network"))
    )
    router.post("/login", api_sessions.store).name("api.auth.login").middleware(
        Throttle(20, 60, prefix="login", key_fn=attrgetter("ip_network"))
    )
    router.middleware(Authenticate()).group(_protected_auth_routes)


def _protected_auth_routes(router: Router) -> None:
    router.get("/me", api_current_users.show).name("api.auth.me")
    router.post("/logout", api_sessions.destroy).name("api.auth.logout")
