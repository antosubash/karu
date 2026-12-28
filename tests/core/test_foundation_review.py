"""Regression tests for the review of startup, configuration, logging and the small helpers."""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import io
import logging
import shutil
import sys
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import pydantic
import pytest
from dotenv import dotenv_values
from starlette.datastructures import MutableHeaders

import karu.runner
from karu import App, Options, Routes, StartupError, dates, log, number, strings
from karu._internal.clock import FrozenClock, SystemClock
from karu._internal.hostpattern import is_valid_host
from karu._internal.json import decode_json, encode_json, encode_json_str
from karu.config import LogConfig, SessionConfig
from karu.config.env import Env, read_testing_env
from karu.config.models import from_env
from karu.console._serve import GracefulServer, build_uvicorn_config
from karu.console.builtin import write_env_key
from karu.log.scrubber import scrub_url, scrub_value
from karu.log.stdlib import StdlibLogHandler
from karu.package import Registrar
from karu.scaffold.source import resolve_karu_source
from karu.testing import TestClient
from karu.testing.asgi import run_lifespan
from karu.tracing.otel import OTelConfig
from karu.web import Request, json_response
from karu.web._readiness import _has_configured_db
from karu.web.asgi import handle_lifespan
from karu.web.proxy import parse_proxies

# --- configuration ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "LOG_CHANNEL",
        "LOG_LEVEL",
    ],
)
def test_a_misspelled_choice_stops_startup(name: str) -> None:
    with pytest.raises(StartupError, match=f"Unsupported {name}: 'sterr'. Use one of: "):
        App(Options(env=read_testing_env({name: "sterr"})))


def test_a_misspelled_choice_in_code_is_refused() -> None:
    with pytest.raises(ValueError, match=r"Unsupported LogConfig\.access_level: 'none'"):
        LogConfig(access_level="none")
    with pytest.raises(ValueError, match=r"Unsupported SessionConfig\.same_site"):
        SessionConfig(same_site="strict ")


def test_choices_ignore_case_and_blank_values_mean_the_default() -> None:
    env = Env({"LOG_LEVEL": "error", "LOG_CHANNEL": "", "APP_URL": " ", "SESSION_COOKIE": ""})
    cfg = from_env(env)
    assert (cfg.log.level, cfg.log.channel) == ("ERROR", "stderr")
    assert cfg.app.url == "http://localhost"
    assert cfg.session.cookie == "karu_session"
    assert env.errors == []


def test_blank_database_url_is_not_a_configured_database() -> None:
    values = {"APP_ENV": "testing", "LOG_CHANNEL": "discard"}
    assert _has_configured_db(App(Options(env=Env({**values, "DB_URL": ""})))) is False
    assert _has_configured_db(App(Options(env=Env({**values, "DB_URL": "sqlite:///x"})))) is True


def test_blank_values_that_mean_none_are_kept() -> None:
    cfg = from_env(Env({"TRACING_ENDPOINT": "", "S3_ENDPOINT": "", "MAIL_USERNAME": ""}))
    assert cfg.tracing.endpoint == ""
    assert cfg.filesystems.s3_endpoint == ""
    assert cfg.mail.username == ""


def test_relative_sqlite_read_urls_are_anchored_at_the_app(tmp_path: Path) -> None:
    cfg = from_env(Env({"DB_READ_URLS": "sqlite:///storage/a.db"}, root=tmp_path))
    assert cfg.database.read_urls[0].get_secret_value() == f"sqlite:///{tmp_path}/storage/a.db"


def test_cache_url_is_a_redis_connection_from_the_start() -> None:
    app = App(Options(env=read_testing_env({"CACHE_URL": "redis://cache:6379/1"})))
    assert app.redis.names() == ("cache",)


# --- app lifecycle ---------------------------------------------------------------------------


async def test_cancelled_startup_runs_the_shutdown_hooks() -> None:
    calls: list[str] = []

    async def hang() -> None:
        calls.append("start")
        await asyncio.sleep(60)

    def register(r: Registrar) -> None:
        r.on_startup(hang)
        r.on_shutdown(lambda: calls.append("stop"))

    app = App(Options(env=read_testing_env(), register=register))
    task = asyncio.create_task(app._startup())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == ["start", "stop"]
    assert app._started is False


async def test_failed_startup_cleans_up_in_the_task_that_started() -> None:
    tasks: list[Any] = []

    def fail() -> None:
        tasks.append(asyncio.current_task())
        raise RuntimeError("boom")

    def register(r: Registrar) -> None:
        r.on_startup(fail)
        r.on_shutdown(lambda: tasks.append(asyncio.current_task()))

    with pytest.raises(StartupError, match="boom"):
        await App(Options(env=read_testing_env(), register=register))._startup()
    assert tasks == [asyncio.current_task()] * 2


async def test_given_http_client_survives_a_restart() -> None:
    class _Http:
        closed = False

        async def close(self) -> None:
            self.closed = True

    http = _Http()
    app = App(Options(env=read_testing_env(), http_client=http))
    for _ in range(2):
        async with app:
            assert app.http is http
    assert http.closed is False


async def test_configured_tracer_is_rebuilt_on_restart() -> None:
    pytest.importorskip("opentelemetry.sdk")
    app = App(Options(env=read_testing_env(), tracer=OTelConfig(service_name="billing")))
    first = app.tracer
    async with app:
        assert app.tracer is first
    async with app:
        assert app.tracer is not first


def test_sampling_follows_the_caller() -> None:
    sampling = pytest.importorskip("opentelemetry.sdk.trace.sampling")
    app = App(
        Options(env=read_testing_env(), tracer=OTelConfig(service_name="x", sample_ratio=0.0))
    )
    tracer: Any = app.tracer
    assert isinstance(tracer.provider.sampler, sampling.ParentBased)


async def test_rate_limiter_follows_a_later_clock() -> None:
    app = App(Options(env=read_testing_env()))
    limiter = app.rate_limiter
    clock = FrozenClock(datetime(2030, 1, 1, tzinfo=UTC))
    app.set_clock(clock)
    limiter_clock: Any = limiter._clock
    assert limiter_clock.now() == clock.now()


async def test_run_lifespan_reports_an_app_that_ends_without_an_answer() -> None:
    async def broken(_scope: Any, _receive: Any, _send: Any) -> None:
        raise LookupError("no route table")

    async def silent(_scope: Any, _receive: Any, _send: Any) -> None:
        return None

    for app, error in ((broken, LookupError), (silent, RuntimeError)):
        with pytest.raises(error):
            async with asyncio.timeout(2), run_lifespan(app):
                pass


def test_disk_and_mailer_names_are_trimmed() -> None:
    r = Registrar(Env({}), from_env(Env({})))
    r.disk(" backup ", object())
    r.mailer(" bulk ", object())
    r.disk("  ", object())
    assert (list(r.disk_items), list(r.mailer_items)) == (["backup"], ["bulk"])
    assert "Disk name must be a non-empty string." in str(r.problems[0])


# --- karu.run --------------------------------------------------------------------------------


@pytest.mark.parametrize("flags", [[], ["--traceback"]])
def test_a_failing_startup_hook_prints_a_clean_redacted_message(
    flags: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail() -> None:
        raise RuntimeError("no connection to redis://user:hunter2@cache")

    options = Options(env=read_testing_env(), register=lambda r: r.on_startup(fail))
    assert karu.runner.run(options, [*flags, "schedule:run"]) == 1
    err = capsys.readouterr().err
    assert "no connection to redis://" in err
    assert ("Traceback" in err) is bool(flags)
    assert "hunter2" not in err


def test_an_app_below_the_python_prefix_is_still_an_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "src" / "app"
    project.mkdir(parents=True)
    (project / "pyproject.toml").touch()
    main = type(sys)("__main__")
    main.__file__ = str(project / "main.py")
    monkeypatch.setitem(sys.modules, "__main__", main)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path))
    assert karu.runner._entry_root() == project

    monkeypatch.setattr(sys, "base_prefix", "/usr")  # the prefix is a virtual environment
    assert karu.runner._entry_root() is None


# --- logging ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    ["db_password", "stripe_secret", "aws_secret_access_key", "secret_key", "ssh_passphrase"],
)
def test_keys_that_end_in_a_secret_name_are_redacted(key: str) -> None:
    assert scrub_value({key: "hunter2", "token_count": 3}) == {key: log.REDACTED, "token_count": 3}


def test_objects_are_redacted_too() -> None:
    @dataclasses.dataclass
    class Login:
        email: str
        password: str

    class Payload(pydantic.BaseModel):
        api_key: str

    class Client:
        def __repr__(self) -> str:
            return "Client(redis://user:hunter2@cache)"

    class Row(NamedTuple):
        password: str

    plain = [Row("hunter2"), SimpleNamespace(password="hun'ter2", name="ann")]
    assert scrub_value(plain) == [
        {"password": log.REDACTED},
        f"namespace(password={log.REDACTED}, name='ann')",
    ]

    class Batch:
        def __repr__(self) -> str:
            return "Batch({'password': 'hunter2', 'size': '3'})"

    assert scrub_value(Batch()) == f"Batch({{'password': {log.REDACTED}, 'size': '3'}})"
    assert "hunter2" not in str(scrub_value(deque([{"password": "hunter2"}])))
    shown = str(scrub_value([Login("a@b.c", "hunter2"), Payload(api_key="hunter2"), Client()]))
    assert "hunter2" not in shown
    assert "a@b.c" in shown


def test_objects_that_mask_their_own_data_keep_doing_so() -> None:
    @dataclasses.dataclass
    class Card:
        number: str

        def __repr__(self) -> str:
            return "Card(****)"

    class Payment(pydantic.BaseModel):
        number: str

        def __repr__(self) -> str:
            return "Payment(****)"

    assert scrub_value([Card("4111"), Payment(number="4111")]) == ["Card(****)", "Payment(****)"]


def test_objects_that_point_back_are_written_once() -> None:
    @dataclasses.dataclass
    class Node:
        children: list[Any]
        up: Any = None

    root = Node([])
    root.children = [Node([], up=root) for _ in range(100)]
    assert scrub_value(root) == {"children": [{"children": [], "up": "..."}] * 100, "up": None}


@pytest.mark.parametrize(
    "text",
    [
        "postgres://a:" * 5000,
        "b" * 60_000,
        "a://b:" * 10_000,
        "a='" * 20_000,
        "&a" * 30_000,
        "password=(" * 6000,
        "password=\\'" * 6000,
        "password=\\'" + "\\" * 60_000,
        "a='\\" * 20_000,
    ],
)
def test_long_text_is_redacted_in_linear_time(text: str) -> None:
    started = time.process_time()  # not the time the other test workers take
    scrub_value([text, SimpleNamespace(text=text)])
    assert time.process_time() - started < 1


@pytest.mark.parametrize("password", ["p'w/x", 'p"w#x', "p@w?x"])
def test_unescaped_database_passwords_are_redacted(password: str) -> None:
    url = f"postgresql://u:{password}@h/db"
    assert scrub_value(url) == f"postgresql://u:{log.REDACTED}@h/db"
    assert scrub_value(f"{{'url': '{url}', 'mail': 'a@b.c'}}").endswith("'mail': 'a@b.c'}")


def test_database_password_with_url_characters_is_redacted() -> None:
    shown = str(scrub_value("failed: postgresql://app:hun/t@er?2#x@db/app"))
    assert "er?2" not in shown
    assert "@db/app" in shown


def test_daily_log_has_one_file_per_day_and_deletes_old_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 7, 1, 23, 59, tzinfo=UTC)
    monkeypatch.setattr(SystemClock, "now", lambda _self: now)
    unrelated = tmp_path / "karu-notes.log"
    unrelated.touch()
    config = LogConfig(channel="daily", path=str(tmp_path / "karu.log"), days=2, format="json")
    # Two loggers stand for two processes that write the same file.
    first, second = log.create_logger(config), log.create_logger(config)
    for day in (1, 2, 3):
        now = datetime(2026, 7, day, 12, 0, tzinfo=UTC)
        first.info(f"first {day}")
        second.info(f"second {day}")
    first._logger.close()
    second._logger.close()

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "karu-2026-07-02.log",
        "karu-2026-07-03.log",
        "karu-notes.log",
    ]
    content = (tmp_path / "karu-2026-07-03.log").read_text()
    assert "first 3" in content
    assert "second 3" in content


@pytest.mark.parametrize("method", ["debug", "info", "warning", "error", "exception", "critical"])
def test_a_stream_that_can_not_be_written_does_not_fail_the_caller(method: str) -> None:
    class FullDisk(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError(28, "No space left on device")

    logger = log.create_logger(LogConfig(level="DEBUG"), stream=FullDisk())
    getattr(logger, method)("order.paid")


def test_a_huge_number_of_log_days_keeps_everything(tmp_path: Path) -> None:
    (tmp_path / "karu-2020-01-01.log").touch()
    log.create_logger(LogConfig(channel="daily", path=str(tmp_path / "karu.log"), days=10**9))
    assert (tmp_path / "karu-2020-01-01.log").exists()


def test_a_log_file_that_cannot_be_written_stops_startup(tmp_path: Path) -> None:
    (tmp_path / "file").touch()
    env = read_testing_env({"LOG_CHANNEL": "daily"})
    with pytest.raises(StartupError, match="file"):
        App(
            Options(
                env=env,
                configure=lambda cfg, _: dataclasses.replace(
                    cfg, log=dataclasses.replace(cfg.log, path=str(tmp_path / "file" / "x.log"))
                ),
            )
        )


def test_a_log_file_that_becomes_unwritable_does_not_raise(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    logger = log.create_logger(LogConfig(channel="daily", path=str(tmp_path / "gone" / "x.log")))
    shutil.rmtree(tmp_path / "gone")
    logger.info("still here")
    assert "still here" in capsys.readouterr().err
    monkeypatch.setattr(sys, "stderr", None)  # a daemon has none
    logger.info("nowhere to go")


def test_a_failing_log_processor_does_not_print_secrets(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(_logger: Any, _name: str, _event: Any) -> Any:
        raise RuntimeError("cannot format")

    env = read_testing_env({"LOG_CHANNEL": "stderr"})
    handler = StdlibLogHandler()
    handler.apps.append(
        App(Options(env=env, log_extra_processors=(broken,), log_secret_keys=("ssn",)))
    )
    handler.handle(
        logging.LogRecord(
            "lib", logging.ERROR, "", 0, "%s %s", ("redis://u:hunter2@c", {"ssn": "hunter2"}), None
        )
    )
    err = capsys.readouterr().err
    assert "cannot format" in err
    assert "hunter2" not in err


def test_an_argument_that_cannot_be_printed_does_not_fail_the_log_call(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Broken:
        def __repr__(self) -> str:
            raise ValueError("no text")

    handler = StdlibLogHandler()
    handler.apps.append(App(Options(env=read_testing_env())))
    handler.handle(logging.LogRecord("lib", logging.ERROR, "", 0, "x %s", (Broken(),), None))
    assert "no text" in capsys.readouterr().err


async def test_serve_redacts_startup_errors_of_an_app_with_its_own_logger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail() -> None:
        raise RuntimeError("no connection to redis://user:hunter2@cache?ssn=hunter3")

    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stderr)
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    for name in ("uvicorn", "uvicorn.error"):
        monkeypatch.setattr(logging.getLogger(name), "handlers", [])
    options = Options(
        env=read_testing_env(),
        logger=logging.getLogger("mine"),
        log_secret_keys=("ssn",),
        register=lambda r: r.on_startup(fail),
    )
    app = App(options)
    config = build_uvicorn_config(app, host="127.0.0.1", port=0, shutdown_timeout=1)
    with pytest.raises(SystemExit):
        async with app.scope():
            await GracefulServer(config).serve()
    assert "no connection to redis://" in stderr.getvalue()
    assert "hunter" not in stderr.getvalue()
    assert logging.getLogger("uvicorn.error").handlers == []


# --- helpers ---------------------------------------------------------------------------------


def test_json_keys_are_written_like_values() -> None:
    class Color(enum.Enum):
        RED = "red"

    keys = {Color.RED: 1, None: 2, True: 3, date(2026, 7, 1): 4, Decimal("1E+2"): 5, 6: 6}
    assert encode_json_str(keys) == ('{"red":1,"null":2,"true":3,"2026-07-01":4,"100":5,"6":6}')


@pytest.mark.parametrize("port", ["²", "8²", "1" * 5000])
def test_ports_with_other_digits_are_refused(port: str) -> None:
    assert is_valid_host(f"example.com:{port}") is False
    raw = [(b"host", b"example.com"), (b"x-forwarded-port", port.encode("latin-1"))]
    _, _, host = parse_proxies("*").apply("10.0.0.1", "http", MutableHeaders(raw=raw))
    assert host == "example.com"


def test_a_date_without_a_time_is_a_local_day() -> None:
    zone = "America/New_York"
    assert dates.start_of_day("2026-07-01", zone) == datetime(2026, 7, 1, 4, tzinfo=UTC)
    assert dates.start_of_day("2026-07-01", zone) == dates.start_of_day(date(2026, 7, 1), zone)
    assert dates.is_today(dates.today(zone).isoformat(), zone)


@pytest.mark.parametrize(
    ("one", "many"),
    [
        *(("movie", "movies"), ("cookie", "cookies"), ("cache", "caches"), ("tie", "ties")),
        *(("hero", "heroes"), ("potato", "potatoes"), ("canvas", "canvases"), ("lens", "lenses")),
        *(("axis", "axes"), ("category", "categories"), ("match", "matches"), ("photo", "photos")),
    ],
)
def test_plurals_round_trip(one: str, many: str) -> None:
    assert strings.plural(one) == many
    assert strings.singular(many) == one


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (lambda: number.format(Decimal("1234567890123456789012345678901.5"), precision=1),
         "1,234,567,890,123,456,789,012,345,678,901.5"),
        (lambda: number.abbreviate(10**30), "1,000,000,000,000,000,000T"),
        (lambda: number.cents(12345678901234567890123456789012),
         "$123,456,789,012,345,678,901,234,567,890.12"),
        (lambda: number.format(-0.001, precision=2), "0.00"),
        (lambda: number.format(2.5, precision=0), "3"),
        (lambda: number.format(1234.5, group_sep=".", decimal_sep=","), "1.234,5"),
        (lambda: number.format(1.5, precision=1, max_precision=3), "1.5"),
    ],
)  # fmt: skip
def test_number_formatting_of_any_size(call: Callable[[], str], expected: str) -> None:
    assert call() == expected


@pytest.mark.parametrize("value", [Decimal("1e400000000"), Decimal("1e-400000000")])
def test_numbers_that_are_huge_once_written_out_are_refused(value: Decimal) -> None:
    with pytest.raises(ValueError, match="too large or too small"):
        number.currency(value)


def test_git_source_with_a_user_in_the_url() -> None:
    source = resolve_karu_source("git+ssh://git@github.com/acme/karu.git@v1")
    assert source is not None
    assert (source["git"], source["rev"]) == ("ssh://git@github.com/acme/karu.git", "v1")
    assert resolve_karu_source("git+https://github.com/acme/karu") == {
        "git": "https://github.com/acme/karu",
        "subdirectory": "packages/karu",
    }
    assert resolve_karu_source("git+file:///srv/karu@v1") == {
        "git": "file:///srv/karu",
        "rev": "v1",
        "subdirectory": "packages/karu",
    }
    with pytest.raises(ValueError, match="Invalid --karu-source git URL"):
        resolve_karu_source("git+github.com/acme/karu")


@pytest.mark.parametrize(
    "secret", [b"hunter2", "hunter2" * 200, "it's \"hunter2", "-----KEY\nhunter2\n-----"]
)
def test_long_and_bytes_secrets_in_reprs_are_redacted(secret: str | bytes) -> None:
    shown = str(scrub_value(SimpleNamespace(private_key=secret, name="ann")))
    assert "hunter2" not in shown
    assert "name='ann'" in shown


def test_query_secrets_follow_the_same_names_as_keys() -> None:
    url = "https://h/x?access_key=a1&github_token=b1&db-password=c1&page=2"
    shown = scrub_value(f"GET {url}")
    assert not any(secret in shown for secret in ("a1", "b1", "c1"))
    assert shown.endswith("&page=2")
    nested = scrub_value("https://h/login?next=/reset?token=a?1&to=https://k/?api_key=b1")
    assert nested == (
        f"https://h/login?next=/reset?token={log.REDACTED}&to=https://k/?api_key={log.REDACTED}"
    )


def test_a_database_url_is_shown_without_its_password() -> None:
    assert scrub_url("postgresql://u:pa ss@h/db") == f"postgresql://u:{log.REDACTED}@h/db"
    shown = f"postgresql://u@srv:{log.REDACTED}@h/db"
    assert scrub_url("postgresql://u@srv:pw@h/db") == shown
    assert scrub_value("failed: postgresql://u@srv:pw@h/db") == f"failed: {shown}"


def test_a_named_tuple_that_masks_a_field_stays_masked() -> None:
    class Pin(NamedTuple):
        code: str

        def __repr__(self) -> str:
            return "Pin(****)"

    assert scrub_value(Pin("1234")) == "Pin(****)"


@pytest.mark.parametrize(
    "lines", ["APP_KEY=one\nX=1\nAPP_KEY=two\n", "APP_KEY=one\nexport APP_KEY = two\nX=1\n"]
)
def test_a_new_app_key_replaces_every_old_one(tmp_path: Path, lines: str) -> None:
    env_path = tmp_path / ".env"
    env_path.write_text(lines)
    write_env_key(env_path, "new")
    assert dotenv_values(env_path) == {"APP_KEY": "new", "X": "1"}
    assert env_path.read_text().count("export APP_KEY=new") == lines.count("export")


async def test_numbers_that_json_cannot_hold_are_null_for_clients_and_kept_in_storage() -> None:
    async def show(request: Request) -> Any:
        return json_response({"x": [float("nan"), float("inf"), 1.5]})

    async with TestClient(App(Options(routes=Routes(bare=lambda r: r.get("/", show))))) as client:
        assert (await client.get("/")).json() == {"x": [None, None, 1.5]}
    assert decode_json(encode_json({"x": float("inf")})) == {"x": float("inf")}


@pytest.mark.parametrize(
    "fields",
    [
        {"cfg": "Config(password='hunter2')"},
        {"cfg": "it's Config(password='hunter2 x')"},
        {"password": 9021090210},
        {"credentials": ["hunter2", "b"]},
        {"credentials": {"basic": ("ann", "hunter2")}},
        {"url": "https://h/?token=hunter2&page=1"},
    ],
)
def test_nested_and_unquoted_secrets_in_reprs_are_redacted(fields: dict[str, Any]) -> None:
    shown = str(scrub_value(SimpleNamespace(**fields, name="ann")))
    assert not any(secret in shown for secret in ("hunter2", "90210"))
    assert shown.startswith("namespace(")


def test_camel_case_names_and_pairs_are_redacted() -> None:
    assert scrub_value(
        {"dbPassword": "x", "AWSSecretKey": "y", "APIkey": "z", "tokenCount": 3}
    ) == {
        "dbPassword": log.REDACTED,
        "AWSSecretKey": log.REDACTED,
        "APIkey": log.REDACTED,
        "tokenCount": 3,
    }
    headers = {"cookie": "sess=abc", "X-API-Key": "k", "host": "h"}
    assert scrub_value(headers.items()) == list(scrub_value(headers).items())
    raw = [(b"cookie", b"sess=abc"), (b"host", b"h")]
    assert "sess" not in str(scrub_value([raw, dict(raw)]))

    class Field(str, enum.Enum):  # noqa: UP042 - str() of a StrEnum member is its value
        PASSWORD = "password"

    assert "hunter2" not in str(scrub_value({Field.PASSWORD: "hunter2"}))


@pytest.mark.parametrize("password", ["pa/ss", "p@ss", "p?s#s"])
def test_unescaped_redis_passwords_are_redacted(password: str) -> None:
    assert scrub_value(f"redis://:{password}@h:6379") == f"redis://:{log.REDACTED}@h:6379"


def test_daily_log_keeps_files_it_did_not_write(tmp_path: Path) -> None:
    archive = tmp_path / "karu-20200101.log"
    archive.touch()
    logger = log.create_logger(LogConfig(channel="daily", path=str(tmp_path / "karu.log"), days=2))
    logger._logger.close()
    assert archive.exists()


async def test_a_startup_error_sent_to_the_server_is_redacted() -> None:
    async def fail() -> None:
        raise RuntimeError("no connection to redis://user:hunter2@cache?ssn=123")

    async def receive() -> dict[str, Any]:
        return {"type": "lifespan.startup"}

    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    await handle_lifespan(receive, send, fail, None, secret_keys=("ssn",))
    assert sent[0]["message"] == (
        f"no connection to redis://user:{log.REDACTED}@cache?ssn={log.REDACTED}"
    )


def test_daily_log_works_in_a_folder_that_cannot_be_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_: Path) -> Any:
        raise PermissionError("no")

    monkeypatch.setattr(Path, "iterdir", refuse)
    logger = log.create_logger(LogConfig(channel="daily", path=str(tmp_path / "karu.log"), days=2))
    logger.info("kept")
    logger._logger.close()
    monkeypatch.undo()
    assert "kept" in next(tmp_path.glob("karu-*.log")).read_text()


def test_a_finalizer_can_log_while_a_daily_log_line_is_written(tmp_path: Path) -> None:
    logger = log.create_logger(LogConfig(channel="daily", path=str(tmp_path / "karu.log")))
    with logger._logger._lock:  # as when garbage collection runs in the middle of a write
        logger.info("nested")
    logger._logger.close()
    assert "nested" in next(tmp_path.glob("karu-*.log")).read_text()


@pytest.mark.parametrize(
    "text",
    [
        "[parameters: {'email': 'a', 'api_token': 'hunter2'}]",
        '{"email": "a", "password":"hunter2"}',
        "C([('password', 'hunter2'), (b'cookie', b'hunter2')])",
        "refresh_token=hunter2&page=1",
    ],
)
def test_secrets_shown_in_messages_are_redacted(text: str) -> None:
    assert "hunter2" not in scrub_value(f"failed: {text}")


@pytest.mark.parametrize("value", ["hash(str(pw))", "'cut off", "\\'cut off", "[f(1), {"])
def test_the_rest_of_a_traceback_stays_readable(value: str) -> None:
    shown = scrub_value(f"  login(password={value}\nValueError: bad salt length")
    assert shown == f"  login(password={log.REDACTED}\nValueError: bad salt length"


def test_a_tuple_with_field_names_and_no_own_repr_can_be_logged() -> None:
    class Point(tuple[int, ...]):
        _fields = ("x", "y")

    assert scrub_value(Point((1, 2))) == "(1, 2)"
