"""Application bootstrap builder for {{app_name}}."""

from __future__ import annotations

from pathlib import Path

from karu import Options, Routes
from karu.auth import ModelUsers
from karu.config import Env

from app import routes
from app.migrations import MIGRATIONS
from app.models import User

APP_ROOT = Path(__file__).resolve().parent.parent


def create_options(env: Env | None = None) -> Options:
    """Construct Options (tests pass a testing ``env``; otherwise APP_ROOT/.env is read)."""
    return Options(
        env=env,
        base_path=APP_ROOT,
        routes=Routes(web=routes.web, api=routes.api),
        migrations=MIGRATIONS,
        users=ModelUsers(User, remember_token_col="remember_token_hash"),  # noqa: S106
        views_path=str(APP_ROOT / "resources" / "views"),
        public_path=str(APP_ROOT / "public"),
    )
