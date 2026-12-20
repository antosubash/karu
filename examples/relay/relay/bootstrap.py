"""Explicit application wiring for Relay (no hidden registries, no module globals)."""

from __future__ import annotations

from pathlib import Path

from karu import Options, Routes
from karu.config import Env, read_env
from relay import routes
from relay.package import RelayPackage

RELAY_ROOT = Path(__file__).resolve().parent.parent

__all__ = ["RELAY_ROOT", "create_options"]


def create_options(env: Env | None = None, *, services: tuple[object, ...] = ()) -> Options:
    """Build Options. ``read_env`` is pinned to this directory: the default ``find_root()``
    would walk up to the monorepo's pyproject.toml and read the wrong ``.env``."""
    return Options(
        env=env if env is not None else read_env(RELAY_ROOT),
        packages=(RelayPackage(),),
        routes=Routes(
            web=routes.web_routes,
            api=routes.api_routes,
            bare=routes.bare_routes,
            api_prefix="/api",
        ),
        services=services,
        views_path=str(RELAY_ROOT / "resources" / "views"),
    )
