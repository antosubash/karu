"""JSON API routes for the Karu starter application, mounted under /api."""

from __future__ import annotations

from app.handlers import api_notes, auth, welcome
from karu.auth import Authenticate
from karu.config import Config
from karu.i18n import SetLocale
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken


def register(router: Router, cfg: Config) -> None:
    """Register stateless JSON routes and session authentication."""
    del cfg
    router.get("/ping", welcome.ping).name("api.ping")
    router.middleware(SetLocale()).group(_notes_routes)

    auth_mw = (EncryptCookies(), StartSession(), SetLocale(), ValidateCSRFToken())
    router.prefix("/auth").middleware(*auth_mw).group(_auth_routes)


def _notes_routes(router: Router) -> None:
    router.get("/notes", api_notes.index).name("api.notes.index")
    router.get("/notes/{note}", api_notes.show).name("api.notes.show")
    router.post("/notes", api_notes.store).name("api.notes.store")


def _auth_routes(router: Router) -> None:
    router.get("/csrf", auth.csrf).name("api.auth.csrf")
    router.post("/register", auth.register).name("api.auth.register")
    router.post("/login", auth.login).name("api.auth.login")
    router.middleware(Authenticate()).group(_protected_auth_routes)


def _protected_auth_routes(router: Router) -> None:
    router.get("/me", auth.me).name("api.auth.me")
    router.post("/logout", auth.logout).name("api.auth.logout")
