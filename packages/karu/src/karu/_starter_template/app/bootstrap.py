"""Application bootstrap builder for {{app_name}}."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from karu import App, Options, Registrar, Routes
from karu.auth import ModelUsers
from karu.config import Config, Env
from karu.i18n import SetLocale
from karu.middleware import MiddlewareStacks
from karu.pwa import PWA

from app.commands import COMMANDS, schedule
from app.database.migrations import MIGRATIONS
from app.database.seeders import SEEDERS
from app.jobs import JOBS
from app.listeners import LISTENERS
from app.models import User
from app.routes import api, channels, web
from app.services import Services

APP_ROOT = Path(__file__).resolve().parent.parent


def _configure(cfg: Config, env: Env) -> Config:
    del env
    return replace(cfg, app=replace(cfg.app, name="{{app_name}}"))


def register(registrar: Registrar) -> None:
    """Add shared services and broadcast channels after all packages have registered."""
    registrar.services(Services.build(registrar.env))
    channels.register(registrar)


def _configure_middleware(stacks: MiddlewareStacks, cfg: Config) -> None:
    del cfg
    # Every response, also a 405 or an unknown API address, gets the browser's language. The
    # web routes add SetLocale() again after the session, which holds the visitor's own choice.
    stacks.global_.append(SetLocale())


def create_options(env: Env | None = None) -> Options:
    """Construct Options (tests pass a testing ``env``; otherwise APP_ROOT/.env is read)."""
    return Options(
        env=env,
        configure=_configure,
        base_path=APP_ROOT,
        routes=Routes(web=web.register, api=api.register, ready="/ready"),
        register=register,
        middleware=_configure_middleware,
        migrations=MIGRATIONS,
        seeders=SEEDERS,
        commands=COMMANDS,
        schedule=schedule.register,
        listeners=LISTENERS,
        jobs=JOBS,
        users=ModelUsers(User, remember_token_col="remember_token_hash"),  # noqa: S106
        views_path=str(APP_ROOT / "resources" / "views"),
        public_path=str(APP_ROOT / "public"),
        pwa=PWA(),
        locales_path=str(APP_ROOT / "locales"),
    )


def create_app() -> App:
    """Build the App for an ASGI server (uvicorn --factory)."""
    return App(create_options())
