"""Web and API route registrations for the Karu starter application."""

from __future__ import annotations

from app.handlers import notes, welcome
from karu.config import Config
from karu.routing import Router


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
