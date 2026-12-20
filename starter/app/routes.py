"""Web and API route registrations for the Karu starter application."""

from __future__ import annotations

from app.handlers import auth, notes, welcome
from karu.config import Config
from karu.inertia import InertiaMiddleware
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken


def web(router: Router, cfg: Config) -> None:
    """Register browser-facing web routes and static Vite asset serving."""
    del cfg
    router.get("/build/{path...}", welcome.build_asset).name("build.asset")
    web_mw = (
        EncryptCookies(),
        StartSession(auth.session_store()),
        InertiaMiddleware(render_errors=True),
        ValidateCSRFToken(),
    )
    router.middleware(*web_mw).group(_inertia_routes)
    router.fallback(welcome.not_found)


def _inertia_routes(router: Router) -> None:
    router.get("/", welcome.index).name("home")
    router.get("/notes", notes.page).name("notes.page")
    router.post("/notes", notes.store_web).name("notes.store_web")


def api(router: Router, cfg: Config) -> None:
    """Register JSON API routes (mounted under /api)."""
    del cfg
    router.get("/ping", welcome.ping).name("api.ping")
    router.get("/notes", notes.index).name("api.notes.index")
    router.get("/notes/{note}", notes.show).name("api.notes.show")
    router.post("/notes", notes.store).name("api.notes.store")

    auth_mw = (EncryptCookies(), StartSession(auth.session_store()), ValidateCSRFToken())
    router.prefix("/auth").middleware(*auth_mw).group(_auth_routes)


def _auth_routes(router: Router) -> None:
    router.get("/csrf", auth.csrf).name("api.auth.csrf")
    router.post("/register", auth.register).name("api.auth.register")
    router.post("/login", auth.login).name("api.auth.login")
    router.middleware(auth.PerRequestAuthenticate()).group(_protected_auth_routes)


def _protected_auth_routes(router: Router) -> None:
    router.get("/me", auth.me).name("api.auth.me")
    router.post("/logout", auth.logout).name("api.auth.logout")
