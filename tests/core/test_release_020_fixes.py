"""Startup hook ownership, stdlib log forwarding, and DB_URL checks at startup."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import socket
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options, Registrar, StartupError
from karu.config import read_testing_env
from karu.config._paths import DB_URL_SCHEMES, db_url_problem
from karu.console._serve import GracefulServer, build_uvicorn_config
from karu.db import DialectCapabilityError, normalize_db_url
from karu.log import create_logger
from karu.log.stdlib import forward_stdlib_logs
from karu.queue import job
from karu.reverb.commands import build_reverb_asgi_app
from karu.testing import run_lifespan


async def test_failed_startup_skips_shutdown_hooks_of_packages_that_never_started() -> None:
    calls: list[str] = []
    failing = True

    def package(name: str, *, fails: bool = False, starts: bool = True) -> Any:
        def register(self: Any, r: Registrar) -> None:
            def start() -> None:
                calls.append(f"start {name}")
                if fails and failing:
                    raise RuntimeError("no connection")

            if starts:
                r.on_startup(start)
            r.on_shutdown(lambda: calls.append(f"stop {name}"))

        return type(name, (), {"register": register})()

    app = App(
        Options(
            env=read_testing_env(),
            packages=[
                package("first"),
                package("second", fails=True),
                package("third"),
                package("no_startup", starts=False),
            ],
        )
    )
    with pytest.raises(StartupError, match="no connection"):
        async with app:
            pass
    assert calls == ["start first", "start second", "stop no_startup", "stop second", "stop first"]

    calls.clear()
    await app.close()  # e.g. in a ``finally``: already shut down, so nothing runs again
    assert calls == []

    failing = False
    async with app:
        pass
    assert calls[3:] == ["stop no_startup", "stop third", "stop second", "stop first"]


async def test_failed_startup_still_closes_what_registration_opened() -> None:
    calls: list[str] = []

    class Broken:
        def register(self, r: Registrar) -> None:
            def fail() -> None:
                raise RuntimeError("no connection")

            r.on_startup(fail)

    class OpensEarly:
        def register(self, r: Registrar) -> None:
            r.on_shutdown(lambda: calls.append("close package pool"))
            r.on_startup(lambda: None)

    def register(r: Registrar) -> None:
        r.packages(Broken(), OpensEarly())
        r.on_startup(lambda: None)
        r.on_shutdown(lambda: calls.append("close app pool"))

    with pytest.raises(StartupError, match="no connection"):
        async with App(Options(env=read_testing_env(), register=register)):
            pass
    assert sorted(calls) == ["close app pool", "close package pool"]


@contextmanager
def _bare_root_logger() -> Generator[None]:
    """The loggers as a real process has them (pytest adds its handlers around each phase)."""
    root, uvicorn_log = logging.getLogger(), logging.getLogger("uvicorn")
    handlers, root.handlers = root.handlers, []
    # uvicorn's default log config, which other tests may have applied, cuts it off from root.
    propagate, uvicorn_log.propagate = uvicorn_log.propagate, True
    try:
        yield
    finally:
        root.handlers = handlers
        uvicorn_log.propagate = propagate


def _app_logging_to(stream: io.StringIO) -> App:
    app = App(
        Options(
            env=read_testing_env(
                {"LOG_LEVEL": "info", "LOG_CHANNEL": "stderr", "LOG_FORMAT": "json"}
            )
        )
    )
    app.logger = create_logger(app.config.log, stream=stream)
    return app


async def test_stdlib_records_reach_the_app_logger_while_it_serves() -> None:
    stream = io.StringIO()
    with _bare_root_logger():
        async with run_lifespan(_app_logging_to(stream)):
            logging.getLogger("karu.cache").info("cached %d", 3)
            logging.getLogger("app.billing").info("paid")
            logging.getLogger("app.billing").debug("hidden: below LOG_LEVEL")
            logging.getLogger("some_library").info("hidden: libraries stay at WARNING")
            logging.getLogger("some_library").warning("careful")
            try:
                raise ValueError("bad amount")
            except ValueError:
                logging.getLogger("app").exception("failed")
        assert logging.getLogger().handlers == []

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    records = [(x["logger"], x["level"], x["event"]) for x in lines if "logger" in x]
    assert records == [
        ("karu.cache", "info", "cached 3"),
        ("app.billing", "info", "paid"),
        ("some_library", "warning", "careful"),
        ("app", "error", "failed"),
    ]
    assert "ValueError: bad amount" in stream.getvalue()
    assert logging.getLogger("karu").level == logging.NOTSET


async def test_apps_in_one_process_share_forwarding_until_the_last_stops() -> None:
    first_out, second_out = io.StringIO(), io.StringIO()
    log = logging.getLogger("app")
    with _bare_root_logger():
        async with run_lifespan(_app_logging_to(second_out)) as _:
            async with run_lifespan(_app_logging_to(first_out)):
                log.info("both")
            log.info("one left")
        assert logging.getLogger().handlers == []
    assert "both" in first_out.getvalue()
    assert "one left" in second_out.getvalue()


async def test_records_of_an_app_with_its_own_logger_do_not_break_forwarding(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stream = io.StringIO()
    own = App(Options(env=read_testing_env(), logger=logging.getLogger("mine")))
    with _bare_root_logger():
        async with run_lifespan(_app_logging_to(stream)), own.scope():
            logging.getLogger("some_library").warning("careful")
    assert "careful" in stream.getvalue()
    assert "Logging error" not in capsys.readouterr().err


async def test_cancelled_startup_stops_forwarding() -> None:
    async def hang() -> None:
        await asyncio.sleep(60)

    app = App(Options(env=read_testing_env(), register=lambda r: r.on_startup(hang)))
    with _bare_root_logger():
        task = asyncio.create_task(app._serve_startup())
        await asyncio.sleep(0.01)
        assert logging.getLogger().handlers
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert logging.getLogger().handlers == []
    await app.close()


def test_logging_configured_by_the_process_is_left_alone() -> None:
    with _bare_root_logger():
        own = logging.NullHandler()
        logging.getLogger().addHandler(own)
        forward_stdlib_logs(_app_logging_to(io.StringIO()))()
        assert logging.getLogger().handlers == [own]

        logging.getLogger().handlers = []
        custom = App(Options(env=read_testing_env(), logger=logging.getLogger("mine")))
        forward_stdlib_logs(custom)
        assert logging.getLogger().handlers == []


@pytest.mark.parametrize("name", ["DB_URL", "DB_READ_URLS"])
def test_unsupported_database_url_fails_startup(name: str) -> None:
    with pytest.raises(StartupError, match=f"Unsupported {name} scheme: 'mysql'") as ei:
        App(Options(env=read_testing_env({name: "mysql://root:hunter2@db/app"})))
    assert "hunter2" not in str(ei.value)
    with pytest.raises(StartupError, match=f"Unsupported {name} value") as ei:
        App(Options(env=read_testing_env({name: "hunter2"})))
    assert "hunter2" not in str(ei.value)


def test_startup_and_engine_accept_the_same_schemes(tmp_path: Path) -> None:
    for scheme in DB_URL_SCHEMES:
        normalize_db_url(f"{scheme}://localhost/app")
        assert db_url_problem(f"{scheme}://localhost/app") is None
        assert (db_url_problem(scheme) or "").startswith("value (not a URL)")
    for scheme in ("mysql", "postgresql+asyncpg", "sqlite+pysqlite"):
        assert repr(scheme) in (db_url_problem(f"{scheme}://x") or "")
        with pytest.raises(DialectCapabilityError):
            normalize_db_url(f"{scheme}://x")


def test_function_job_rejects_arguments_it_cannot_store_by_name() -> None:
    @job
    def many(*ids: int) -> None: ...

    @job
    def positional_only(user_id: int, /) -> None: ...

    @job
    def flexible(user_id: int, *rest: int) -> None: ...

    with pytest.raises(TypeError, match="'ids'"):
        many(1, 2)
    with pytest.raises(TypeError, match="'user_id'"):
        positional_only(1)
    with pytest.raises(TypeError, match="'rest'"):
        flexible(1, 2)
    assert flexible(1).to_payload() == {"user_id": 1}


def test_basic_config_with_force_takes_over_from_forwarding() -> None:
    stream = io.StringIO()
    with _bare_root_logger():
        undo = forward_stdlib_logs(_app_logging_to(io.StringIO()))
        logging.basicConfig(level=logging.INFO, stream=stream, force=True)
        logging.getLogger("some_library").info("hello")
        undo()
        root = logging.getLogger()
        assert len(root.handlers) == 1
        root.setLevel(logging.WARNING)
    assert "hello" in stream.getvalue()


@pytest.mark.parametrize(
    ("channel", "level"),
    [("null", "info"), ("stderr", "info"), ("unknown", "info"), ("stderr", "critical")],
)
async def test_serve_explains_a_failed_start_on_stderr(
    channel: str, level: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail() -> None:
        raise RuntimeError("no connection to redis://user:hunter2@cache")

    env = read_testing_env({"LOG_CHANNEL": channel, "LOG_LEVEL": level})
    app = App(Options(env=env, register=lambda r: r.on_startup(fail)))
    with _bare_root_logger():
        undo = forward_stdlib_logs(app)
        config = build_uvicorn_config(app, host="127.0.0.1", port=0, shutdown_timeout=1)
        try:
            with pytest.raises(SystemExit):
                await GracefulServer(config).serve()
        finally:
            undo()
    err = capsys.readouterr().err
    on_stderr = (channel, level) in {("stderr", "info"), ("unknown", "info")}
    assert err.count("no connection") == (1 if on_stderr else 0)
    assert ("use LOG_CHANNEL=stderr" in err) is not on_stderr
    assert "hunter2" not in err


async def test_reverb_server_reports_a_port_in_use(capsys: pytest.CaptureFixture[str]) -> None:
    app = App(Options(env=read_testing_env({"LOG_CHANNEL": "null"})))
    with _bare_root_logger(), socket.create_server(("127.0.0.1", 0)) as taken:
        undo = forward_stdlib_logs(app)
        config = build_uvicorn_config(
            build_reverb_asgi_app(app, ws_path="/app"),
            host="127.0.0.1",
            port=taken.getsockname()[1],
            shutdown_timeout=1,
        )
        try:
            with pytest.raises(SystemExit):
                await GracefulServer(config).serve()
        finally:
            undo()
    assert "LOG_CHANNEL=null" in capsys.readouterr().err
