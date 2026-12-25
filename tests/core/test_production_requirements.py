"""Production refuses to serve or work without APP_KEY and, with a database, DB_URL."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from karu import App, Options
from karu._internal.errors import StartupError
from karu.config.env import Env
from karu.console.runner import Console
from karu.crypt import generate_key
from karu.migrate import Migration
from karu.schema import Schema


async def _up(schema: Schema) -> None:
    del schema


_MIGRATIONS = (Migration("0001_things", _up),)


def _app(values: dict[str, str], tmp_path: Path, **options: Any) -> App:
    return App(Options(env=Env(values, root=tmp_path), **options))


@pytest.mark.parametrize("env", [{}, {"APP_ENV": "prod", "APP_KEY": " "}])
async def test_a_server_does_not_start_without_a_key(env: dict[str, str], tmp_path: Path) -> None:
    app = _app(env, tmp_path)
    with pytest.raises(StartupError, match="without APP_KEY"):
        await app._serve_startup()


async def test_an_app_with_migrations_needs_a_database_url(tmp_path: Path) -> None:
    key = {"APP_KEY": generate_key()}
    for url in ({}, {"DB_URL": ""}):
        app = _app(key | url, tmp_path, migrations=_MIGRATIONS)
        with pytest.raises(StartupError, match="without DB_URL"):
            app.check_production()
    chosen = {"DB_URL": "sqlite+aiosqlite:///storage/karu.db"}
    _app(key | chosen, tmp_path, migrations=_MIGRATIONS).check_production()
    _app(key, tmp_path).check_production()  # no database, so none to name


def test_a_database_driver_needs_a_database_url(tmp_path: Path) -> None:
    app = _app({"APP_KEY": generate_key(), "SESSION_DRIVER": "database"}, tmp_path)
    with pytest.raises(StartupError, match="without DB_URL"):
        app.check_production()


@pytest.mark.parametrize("env", ["local", "testing", "staging"])
def test_other_environments_are_not_held_to_it(env: str, tmp_path: Path) -> None:
    _app({"APP_ENV": env}, tmp_path, migrations=_MIGRATIONS).check_production()


async def test_workers_are_refused_and_one_off_commands_are_not(tmp_path: Path) -> None:
    app = _app({}, tmp_path)
    console = Console(app=app, commands=app.commands)
    with pytest.raises(StartupError, match="without APP_KEY"):
        await console.arun(["schedule:work"])
    for argv in (
        ["schedule:run"],
        ["queue:work", "--once"],
        ["reverb:start", "--port=0"],
        ["serve", "--port=0"],
    ):
        with pytest.raises(StartupError, match="without APP_KEY"):
            await console.arun(argv)
    assert await console.arun(["route:list"]) == 0
