"""Round-5 DX regressions for F3: `.env` resolves from the app, not the current directory."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest
from rich.console import Console as RichConsole

from karu import App, Options
from karu.config import read_env
from karu.console import Console

_CLEAN_KEYS = (
    "APP_URL",
    "APP_ENV",
    "APP_DEBUG",
    "APP_KEY",
    "CACHE_DRIVER",
    "DB_URL",
    "KARU_APP",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _CLEAN_KEYS:
        monkeypatch.delenv(key, raising=False)


def _write_app(root: Path, name: str = "ledgerish") -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".env").write_text(
        f"APP_URL=https://{name}.example\nAPP_ENV=local\nCACHE_DRIVER=file\n", encoding="utf-8"
    )
    (root / "main.py").write_text(
        "import karu\n\nraise SystemExit(karu.run(karu.Options()))\n", encoding="utf-8"
    )


def test_options_base_path_selects_the_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_env: None
) -> None:
    app_root = tmp_path / "app"
    _write_app(app_root)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    app = App(Options(base_path=str(app_root)))
    assert app.config.app.url == "https://ledgerish.example"
    assert app.env.root == app_root.resolve()
    assert app.env.dotenv_path == (app_root / ".env").resolve()


def test_read_env_records_missing_dotenv_as_none(tmp_path: Path, clean_env: None) -> None:
    env = read_env(tmp_path)
    assert env.dotenv_path is None


def test_relative_sqlite_url_is_anchored_at_the_app_root(tmp_path: Path, clean_env: None) -> None:
    (tmp_path / ".env").write_text("DB_URL=sqlite+aiosqlite:///storage/x.db\n", encoding="utf-8")
    app = App(Options(base_path=str(tmp_path)))
    url = app.config.database.url.get_secret_value()
    assert url == f"sqlite+aiosqlite:///{tmp_path.resolve()}/storage/x.db"
    # The framework default is anchored too.
    (tmp_path / ".env").write_text("APP_ENV=local\n", encoding="utf-8")
    default_url = App(Options(base_path=str(tmp_path))).config.database.url.get_secret_value()
    assert default_url == f"sqlite+aiosqlite:///{tmp_path.resolve()}/storage/karu.db"


def test_absolute_and_memory_sqlite_urls_are_untouched(tmp_path: Path, clean_env: None) -> None:
    for url in ("sqlite+aiosqlite:///:memory:", "sqlite+aiosqlite:////srv/db.sqlite"):
        (tmp_path / ".env").write_text(f"DB_URL={url}\n", encoding="utf-8")
        app = App(Options(base_path=str(tmp_path)))
        assert app.config.database.url.get_secret_value() == url


def test_run_from_another_directory_reads_the_entry_scripts_env(tmp_path: Path) -> None:
    app_root = tmp_path / "ledger"
    _write_app(app_root)
    env = {k: v for k, v in os.environ.items() if k not in _CLEAN_KEYS}
    proc = subprocess.run(  # noqa: S603
        [sys.executable, str(app_root / "main.py"), "info"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    assert "file" in proc.stdout
    assert "local" in proc.stdout
    assert str((app_root / ".env").resolve()) in proc.stdout.replace("\n", "")


async def test_info_shows_env_file_and_drivers(tmp_path: Path, clean_env: None) -> None:
    _write_app(tmp_path)
    app = App(Options(base_path=str(tmp_path)))
    buf = io.StringIO()
    con = RichConsole(file=buf, force_terminal=False, no_color=True, width=200)
    assert await Console(app=app, console=con).arun(["info"], enter_app=False) == 0
    out = buf.getvalue()
    for label in ("Env File", "Database", "Cache", "Queue", "Session"):
        assert label in out
    assert str(tmp_path.resolve() / ".env") in out
    assert "sqlite" in out
