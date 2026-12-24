"""Application bootstrap builder for the Karu starter app."""

from __future__ import annotations

from pathlib import Path

from app.commands import COMMANDS, schedule
from app.database.migrations import MIGRATIONS
from app.database.seeders import SEEDERS
from app.jobs import JOBS
from app.listeners import LISTENERS
from app.models import User
from app.routes import api, channels, web
from app.services import Services
from karu import App, Options, Registrar, Routes
from karu.auth import ModelUsers
from karu.config import Env

STARTER_ROOT = Path(__file__).resolve().parent.parent


def register(registrar: Registrar) -> None:
    """Add shared services and broadcast channels after all packages have registered."""
    registrar.services(Services.build(registrar.env))
    channels.register(registrar)


def create_options(env: Env | None = None) -> Options:
    """Construct Options for the starter app without mutating os.environ."""
    return Options(
        env=env,
        base_path=STARTER_ROOT,
        routes=Routes(web=web.register, api=api.register),
        register=register,
        migrations=MIGRATIONS,
        seeders=SEEDERS,
        commands=COMMANDS,
        schedule=schedule.register,
        listeners=LISTENERS,
        jobs=JOBS,
        users=ModelUsers(User, remember_token_col="remember_token_hash"),  # noqa: S106
        views_path=str(STARTER_ROOT / "resources" / "views"),
        public_path=str(STARTER_ROOT / "public"),
    )


def create_app() -> App:
    """Build the App for an ASGI server (uvicorn --factory)."""
    return App(create_options())
