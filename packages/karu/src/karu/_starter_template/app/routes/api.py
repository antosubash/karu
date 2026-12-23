"""JSON API routes for {{app_name}}, mounted under /api."""

from __future__ import annotations

from karu.config import Config
from karu.routing import Router

from app.handlers import welcome


def register(router: Router, cfg: Config) -> None:
    """Register JSON API routes."""
    del cfg
    router.get("/ping", welcome.ping).name("api.ping")
