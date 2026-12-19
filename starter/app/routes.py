"""Web and API route registrations for the Karu starter application."""

from __future__ import annotations

from app.handlers import auth, notes, welcome
from karu.auth import Authenticate
from karu.config import Config
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken


def web(router: Router, cfg: Config) -> None:
    """Register browser-facing web routes."""
    del cfg
    router.get("/", welcome.index).name("home")


def api(router: Router, cfg: Config) -> None:
    """Register JSON API routes (mounted under /api)."""
    del cfg
    router.get("/ping", welcome.ping).name("api.ping")
    router.get("/notes", notes.index).name("api.notes.index")
    router.get("/notes/{note}", notes.show).name("api.notes.show")
    router.post("/notes", notes.store).name("api.notes.store")

    auth_mw = (EncryptCookies(), StartSession(auth.SESSION_STORE), ValidateCSRFToken())
    router.prefix("/auth").middleware(*auth_mw).group(_auth_routes)


def _auth_routes(router: Router) -> None:
    router.get("/csrf", auth.csrf).name("api.auth.csrf")
    router.post("/register", auth.register).name("api.auth.register")
    router.post("/login", auth.login).name("api.auth.login")
    router.middleware(Authenticate(auth.GUARD)).group(_protected_auth_routes)


def _protected_auth_routes(router: Router) -> None:
    router.get("/me", auth.me).name("api.auth.me")
    router.post("/logout", auth.logout).name("api.auth.logout")
