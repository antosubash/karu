"""What the app says at startup about settings, extras, services, migrations and tables."""

from __future__ import annotations

import dataclasses
import importlib.util
import logging
import re
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options
from karu._boot_checks import misspelled_settings, warn_risky_settings, warn_setting_names
from karu._boot_state_checks import _reason, warn_about_state
from karu._internal.errors import StartupError
from karu.config._known import KNOWN_SETTINGS
from karu.config.env import Env, read_testing_env
from karu.migrate.migration import Migration
from karu.web._readiness import build_readiness_response

_SOURCE = Path(__file__).parents[2] / "packages" / "karu" / "src" / "karu"


class _Logger:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def warning(self, event: str, *, detail: str = "") -> None:
        self.events.append((event, detail))

    def info(self, *args: Any, **kwargs: Any) -> None: ...

    debug = error = exception = info


def _app(env: dict[str, str], tmp_path: Path, **options: Any) -> tuple[App, _Logger]:
    values = {"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}", **env}
    app = App(Options(env=read_testing_env(values), base_path=tmp_path, **options))
    logger = _Logger()
    app.logger = logger
    return app, logger


async def _create_nothing(schema: Any) -> None: ...


_MIGRATIONS = (Migration("2026_01_01_first", _create_nothing),)


def test_every_setting_karu_reads_is_known() -> None:
    read = re.compile(
        r"env\.(?:get|string|bool_|int_|choice|float_|duration|list_|secret|has|require)"
        r'\(\s*"([A-Z][A-Z0-9_]*)"'
    )
    names = {
        name
        for path in _SOURCE.rglob("*.py")
        if "_starter_template" not in path.parts
        for name in read.findall(path.read_text(encoding="utf-8"))
    }
    assert not names - KNOWN_SETTINGS - {"STRIPE_KEY"}


def test_misspelled_settings_are_named() -> None:
    env = Env(
        {
            "QUEUE_DRVER": "redis",
            "DB_URl": "x",
            "APP_URI": "x",
            "HOME": "/root",
            "SERVER_URL": "x",
            "SESSION_PATHS": "x",
            "SESSION_PATH": "/",
            "MY_OWN_PATH": "x",
            "AWS_ACCESS_KEY_ID": "x",
            "AWS_REGION": "x",
            "API_TIMEOUT_MS": "5000",
            "API_TIMEOUT": "5",
            "DDB_URL": "x",
            "MAIL_POR": "25",
        }
    )
    assert dict(misspelled_settings(env)) == {
        "QUEUE_DRVER": "QUEUE_DRIVER",
        "DB_URl": "DB_URL",
        "APP_URI": "APP_URL",
        "MAIL_POR": "MAIL_PORT",
    }


def test_a_setting_the_app_reads_itself_is_not_a_typo() -> None:
    env = Env({"APP_URL_2": "x"})
    env.string("APP_URL_2")
    assert not list(misspelled_settings(env))


@pytest.mark.parametrize(
    ("app_env", "meant"),
    [
        ("dev", "local"),
        ("development", "local"),
        ("lcoal", "local"),
        ("stagging", "staging"),
        ("prodution", "production"),
        ("Producton", "production"),
        ("prd", "production"),
    ],
)
def test_a_mistyped_app_env_is_pointed_out(app_env: str, meant: str, tmp_path: Path) -> None:
    app, logger = _app({"APP_ENV": app_env}, tmp_path)
    warn_setting_names(app)
    details = [str(data) for event, data in logger.events if event == "config.unknown_env"]
    assert len(details) == 1
    assert f"Did you mean {meant}?" in details[0]


@pytest.mark.parametrize(
    "app_env", ["qa", "uat", "demo", "preview", "preprod", "preproduction", "stage", "PROD"]
)
def test_an_app_env_of_its_own_is_left_alone(app_env: str, tmp_path: Path) -> None:
    app, logger = _app({"APP_ENV": app_env}, tmp_path)
    warn_setting_names(app)
    assert "config.unknown_env" not in [event for event, _ in logger.events]


@pytest.mark.parametrize(
    ("setting", "module", "options"),
    [
        ({"CACHE_DRIVER": "redis", "REDIS_URL": "redis://localhost"}, "redis", {}),
        ({"MAIL_MAILER": "smtp"}, "aiosmtplib", {}),
        (
            {},
            "bcrypt",
            {
                "configure": lambda cfg, _: dataclasses.replace(
                    cfg, hashing=dataclasses.replace(cfg.hashing, driver="bcrypt")
                )
            },
        ),
        ({"DB_URL": "postgresql://localhost/app"}, "psycopg", {}),
    ],
)
def test_a_missing_extra_stops_the_app(
    setting: dict[str, str],
    module: str,
    options: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    find = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a: None if name == module else find(name, *a)
    )
    with pytest.raises(StartupError, match=rf"needs the '{module}' package.*karu\["):
        _app(setting, tmp_path, **options)


def test_risky_production_settings_warn(tmp_path: Path) -> None:
    app, logger = _app(
        {
            "APP_ENV": "production",
            "SESSION_SECURE_COOKIE": "false",
            "OPENAPI_ENABLED": "true",
            "METRICS_ENABLED": "true",
        },
        tmp_path,
    )
    warn_risky_settings(app)
    assert {event for event, _ in logger.events} == {
        "security.session_cookie_insecure",
        "mail.not_delivered",
        "security.api_docs_public",
        "security.metrics_public",
    }


def test_metrics_with_several_workers_warn(tmp_path: Path) -> None:
    app, logger = _app(
        {
            "APP_ENV": "local",
            "METRICS_ENABLED": "true",
            "SERVER_WORKERS": "4",
            "BROADCAST_DRIVER": "redis",
            "REDIS_URL": "redis://localhost",
        },
        tmp_path,
    )
    warn_risky_settings(app)
    assert [event for event, _ in logger.events] == ["metrics.per_process"]


def test_local_settings_do_not_warn_about_production(tmp_path: Path) -> None:
    app, logger = _app({"APP_ENV": "local", "SESSION_SECURE_COOKIE": "false"}, tmp_path)
    warn_risky_settings(app)
    assert not logger.events


async def test_pending_migrations_warn_and_fail_readiness(tmp_path: Path) -> None:
    app, logger = _app({"APP_ENV": "local"}, tmp_path, migrations=_MIGRATIONS)
    async with app.scope():
        await warn_about_state(app)
        assert [event for event, _ in logger.events] == ["database.pending_migrations"]
        assert (await build_readiness_response(app)).status == 503

        await app.migrator().run()
        logger.events.clear()
        await warn_about_state(app)
        assert not logger.events
        assert (await build_readiness_response(app)).status == 200
    await app.close()


async def test_a_missing_driver_table_warns(tmp_path: Path) -> None:
    app, logger = _app({"APP_ENV": "local", "QUEUE_DRIVER": "database"}, tmp_path)
    async with app.scope():
        await warn_about_state(app)
    await app.close()
    [(event, detail)] = logger.events
    assert event == "database.missing_table"
    assert "create_queue_tables" in detail


async def test_services_that_are_down_warn_without_stopping(tmp_path: Path) -> None:
    app, logger = _app(
        {
            "APP_ENV": "local",
            "DB_URL": "postgresql://nobody@127.0.0.1:1/none",
            "REDIS_URL": "redis://127.0.0.1:1",
        },
        tmp_path,
    )
    async with app.scope():
        await warn_about_state(app)
    await app.close()
    assert [event for event, _ in logger.events] == ["startup.service_unreachable"] * 2


def test_checks_are_quiet_in_tests(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    app, logger = _app({"QUEUE_DRVER": "x"}, tmp_path)
    warn_setting_names(app)
    warn_risky_settings(app)
    assert not logger.events


async def test_a_driver_table_is_checked_on_the_default_database(tmp_path: Path) -> None:
    app = App(
        Options(
            env=Env({"APP_ENV": "local", "APP_KEY": "", "QUEUE_DRIVER": "database"}, root=tmp_path),
            base_path=tmp_path,
        )
    )
    logger = _Logger()
    app.logger = logger
    (tmp_path / "storage").mkdir()
    async with app.scope():
        await warn_about_state(app)
    await app.close()
    assert [event for event, _ in logger.events] == ["database.missing_table"]


@pytest.mark.parametrize(
    ("setting", "module"),
    [
        ({"QUEUE_DRIVER": "database"}, "aiosqlite"),
        ({"CACHE_DRIVER": "database"}, "sqlalchemy"),
        ({"CACHE_DRIVER": "failover", "REDIS_URL": "redis://localhost"}, "redis"),
    ],
)
def test_a_driver_on_the_default_database_or_failover_needs_its_extra(
    setting: dict[str, str], module: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    find = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a: None if name == module else find(name, *a)
    )
    env = Env({"APP_ENV": "local", **setting}, root=tmp_path)
    with pytest.raises(StartupError, match=rf"needs the '{module}' package"):
        App(Options(env=env, base_path=tmp_path))


def test_openai_variables_are_not_typos() -> None:
    assert not list(misspelled_settings(Env({"OPENAI_API_VERSION": "x", "OPENAI_VERSION": "x"})))


def test_the_unreachable_warning_says_what_the_server_said() -> None:
    refused = 'connection to server failed: FATAL:  database "shop" does not exist\nmore'
    assert _reason(RuntimeError(refused)) == 'RuntimeError: database "shop" does not exist'


@pytest.mark.parametrize(
    "message",
    [
        "failed to resolve host 'HUNTER2@localhost'",
        "Port could not be cast to integer value as 'HUNTER2'",
        "netloc 'u:HUNTER2@h' contains invalid characters",
    ],
)
def test_the_unreachable_warning_never_quotes_a_url(message: str) -> None:
    assert _reason(ValueError(message)) == "ValueError"


async def test_workflows_on_sync_queue_warn_at_serve_not_init(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from karu.crypt import generate_key
    from karu.workflow import Workflow, WorkflowContext

    class _DemoWorkflow(Workflow):
        name = "demo_wf"

        async def run(self, ctx: WorkflowContext, payload: dict[str, str]) -> dict[str, str]:
            return payload

    caplog.set_level(logging.WARNING)
    app = App(
        Options(
            env=Env(
                {"APP_ENV": "local", "APP_KEY": generate_key(), "QUEUE_DRIVER": "sync"},
                root=tmp_path,
            ),
            base_path=tmp_path,
            workflows=(_DemoWorkflow,),
        )
    )
    # Constructing the app (e.g. for docs:search / openapi:export) stays quiet.
    assert not any("QUEUE_DRIVER=sync" in rec.getMessage() for rec in caplog.records)

    logger = _Logger()
    app.logger = logger
    warn_risky_settings(app)
    assert [event for event, _ in logger.events] == ["workflow.sync_queue"]
    await app.close()
