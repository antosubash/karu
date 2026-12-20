"""Application bootstrap builder for {{app_name}}."""

from __future__ import annotations

from pathlib import Path

from karu import Options, Routes
from karu.config import Env

from app import routes

APP_ROOT = Path(__file__).resolve().parent.parent


def create_options(env: Env | None = None) -> Options:
    """Construct Options for {{app_name}} without mutating os.environ."""
    return Options(
        env=env,
        routes=Routes(web=routes.web, api=routes.api),
        views_path=str(APP_ROOT / "resources" / "views"),
        public_path=str(APP_ROOT / "public"),
    )
