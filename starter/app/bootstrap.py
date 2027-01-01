"""Application bootstrap builder for the Karu starter app."""

from __future__ import annotations

from pathlib import Path

from karu_contrib.admin import AdminPackage, Resource, anyone

from app.commands import COMMANDS, schedule
from app.database.migrations import MIGRATIONS
from app.database.seeders import SEEDERS
from app.jobs import JOBS
from app.listeners import LISTENERS
from app.models import Note, User
from app.models.note import BODY_LENGTH, TITLE_LENGTH
from app.routes import api, channels, web
from app.services import Services
from karu import App, Options, Registrar, Routes
from karu.auth import ModelUsers
from karu.config import Config, Env
from karu.i18n import SetLocale, gettext_noop
from karu.middleware import MiddlewareStacks
from karu.pwa import PWA
from karu.validation import MaxLen, field

STARTER_ROOT = Path(__file__).resolve().parent.parent


def register(registrar: Registrar) -> None:
    """Add shared services and broadcast channels after all packages have registered."""
    registrar.services(Services.build(registrar.env))
    channels.register(registrar)


def _configure_middleware(stacks: MiddlewareStacks, cfg: Config) -> None:
    del cfg
    # Every response, also a 405 or an unknown API address, gets the browser's language. The
    # web routes add SetLocale() again after the session, which holds the visitor's own choice.
    stacks.global_.append(SetLocale())


def _admin_panel() -> AdminPackage:
    """The panel at /admin, for the people let in with admin:grant."""
    created_at, updated_at = gettext_noop("Created at"), gettext_noop("Updated at")
    return AdminPackage(
        # The starter has no roles, so everyone let in with admin:grant may also look after the
        # running app: jobs, tasks and the cache. Jobs can hold private data (see README.md).
        can_operate=anyone,
        resources=(
            Resource(
                Note,
                label=gettext_noop("Notes"),
                labels={
                    "title": gettext_noop("Title"),
                    "body": gettext_noop("Body"),
                    "created_at": created_at,
                    "updated_at": updated_at,
                },
                rules=(field("title", MaxLen(TITLE_LENGTH)), field("body", MaxLen(BODY_LENGTH))),
                can_create=anyone,
                can_edit=anyone,
                can_delete=anyone,
            ),
            Resource(
                User,
                label=gettext_noop("Users"),
                labels={
                    "name": gettext_noop("Name"),
                    "email": gettext_noop("Email"),
                    "email_verified_at": gettext_noop("Email verified at"),
                    "created_at": created_at,
                    "updated_at": updated_at,
                },
                columns=(User.name, User.email),
            ),
        ),
    )


def create_options(env: Env | None = None) -> Options:
    """Construct Options for the starter app without mutating os.environ."""
    return Options(
        env=env,
        packages=(_admin_panel(),),
        base_path=STARTER_ROOT,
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
        views_path=str(STARTER_ROOT / "resources" / "views"),
        public_path=str(STARTER_ROOT / "public"),
        pwa=PWA(),
        locales_path=str(STARTER_ROOT / "locales"),
    )


def create_app() -> App:
    """Build the App for an ASGI server (uvicorn --factory)."""
    return App(create_options())
