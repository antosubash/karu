"""Application bootstrap builder for the Karu starter app."""

from __future__ import annotations

from pathlib import Path

from app import routes
from app.handlers import auth
from app.migrations import MIGRATIONS
from app.seeders import NoteSeeder
from karu import Options, Routes
from karu.config import Env

STARTER_ROOT = Path(__file__).resolve().parent.parent


def create_options(env: Env | None = None) -> Options:
    """Construct Options for the starter app without mutating os.environ."""
    return Options(
        env=env,
        routes=Routes(web=routes.web, api=routes.api),
        migrations=MIGRATIONS,
        seeders=(NoteSeeder,),
        users=auth.user_provider(),
        session_store=auth.session_store(),
        views_path=str(STARTER_ROOT / "resources" / "views"),
        public_path=str(STARTER_ROOT / "public"),
    )
