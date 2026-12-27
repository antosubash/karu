"""Targeted tests for v0.1.0 cleanup, tracing wiring, reverb stack, stale reads, and inflector."""

from __future__ import annotations

import dataclasses
import importlib
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

import karu
from karu import App, Options, OTelConfig, Routes, StartupError
from karu.config import (
    Env,
    FilesystemsConfig,
    InertiaConfig,
    MailConfig,
    RedisConfig,
    ViewsConfig,
)
from karu.db import DB
from karu.db.dialect import get_dialect, normalize_db_url
from karu.db.errors import DialectCapabilityError
from karu.httpclient import Client
from karu.middleware import MiddlewareStacks, PreventStaleDatabaseReads, TrustHosts
from karu.reverb.commands import build_reverb_asgi_app
from karu.routing import Router
from karu.testing import HttpFake, RecordingTracer, TestClient
from karu.tracing import (
    OTelTracer,
    TraceContext,
    active_traceparent,
    current_trace_context,
    parse_traceparent,
)
from karu.web import Request, Response, json_response

REPO_ROOT = Path(__file__).resolve().parents[2]
_VALID_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
_VALID_SPAN_ID = "00f067aa0ba902b7"
_VALID_TRACEPARENT = f"00-{_VALID_TRACE_ID}-{_VALID_SPAN_ID}-01"


def _test_env(**overrides: str) -> Env:
    base = {
        "APP_ENV": "testing",
        "APP_URL": "http://testserver",
        "DB_URL": "sqlite+aiosqlite:///:memory:",
    }
    base.update(overrides)
    return Env(base)


# ---------------------------------------------------------------------------
# 1. Packaging extras & public exports
# ---------------------------------------------------------------------------


def test_dead_extras_removed_and_mysql_dsn_still_raises() -> None:
    data = tomllib.loads((REPO_ROOT / "packages/karu/pyproject.toml").read_text("utf-8"))
    extras = data["project"]["optional-dependencies"]
    assert "mysql" not in extras
    assert "websockets" not in extras
    assert "postgres" in extras
    assert "sqlite" in extras
    assert "otel" in extras

    with pytest.raises(DialectCapabilityError, match="Unsupported database URL scheme"):
        normalize_db_url("mysql://user:pass@localhost/app")


def test_new_public_config_and_helper_exports() -> None:
    assert karu.OTelConfig is OTelConfig
    assert karu.config.FilesystemsConfig is FilesystemsConfig
    assert karu.config.InertiaConfig is InertiaConfig
    assert karu.config.MailConfig is MailConfig
    assert karu.config.RedisConfig is RedisConfig
    assert karu.config.ViewsConfig is ViewsConfig
    assert karu.middleware.PreventStaleDatabaseReads is PreventStaleDatabaseReads
    assert callable(karu.strings.plural)
    assert callable(karu.strings.singular)


# ---------------------------------------------------------------------------
# 2. TracingConfig env auto-wiring & W3C traceparent propagation
# ---------------------------------------------------------------------------


def test_tracing_config_env_auto_wires_otel_tracer(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[OTelConfig] = []

    class _DummyTracer:
        def start_span(self, name: str, attributes: dict[str, Any] | None = None) -> Any:
            return RecordingTracer().start_span(name, attributes)

    def _fake_from_config(_cls: type[OTelTracer], cfg: OTelConfig) -> Any:
        captured.append(cfg)
        return _DummyTracer()

    monkeypatch.setattr(OTelTracer, "from_config", classmethod(_fake_from_config))

    app = App(
        Options(
            env=_test_env(
                TRACING_ENABLED="true",
                TRACING_ENDPOINT="http://127.0.0.1:4318/v1/traces",
            ),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, tracing=dataclasses.replace(cfg.tracing, service_name="orders-api")
            ),
        )
    )
    assert len(captured) == 1
    assert captured[0].service_name == "orders-api"
    assert captured[0].otlp_endpoint == "http://127.0.0.1:4318/v1/traces"
    assert isinstance(app.tracer, _DummyTracer)

    # Explicit Options.tracer takes precedence over TRACING_ENABLED=true.
    captured.clear()
    explicit = RecordingTracer()
    app2 = App(Options(env=_test_env(TRACING_ENABLED="true"), tracer=explicit))
    assert app2.tracer is explicit
    assert captured == []

    # Invalid settings fail fast with StartupError; omitting service_name uses the default.
    with pytest.raises(StartupError, match="sample_ratio"):
        App(
            Options(
                env=_test_env(TRACING_ENABLED="true"),
                configure=lambda cfg, _: dataclasses.replace(
                    cfg, tracing=dataclasses.replace(cfg.tracing, sample_ratio=2.0)
                ),
            )
        )
    with pytest.raises(StartupError, match="service_name"):
        App(
            Options(
                env=_test_env(TRACING_ENABLED="true"),
                configure=lambda cfg, _: dataclasses.replace(
                    cfg, tracing=dataclasses.replace(cfg.tracing, service_name="   ")
                ),
            )
        )
    App(Options(env=_test_env(TRACING_ENABLED="true")))
    assert captured[0].service_name == "karu"


def test_tracing_config_env_missing_otel_raises_startup_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_import = importlib.import_module

    def _missing_otel(name: str, package: str | None = None) -> Any:
        if name.startswith("opentelemetry"):
            raise ModuleNotFoundError(f"No module named {name!r}")
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _missing_otel)

    with pytest.raises(StartupError, match=r"karu\[otel\]"):
        App(Options(env=_test_env(TRACING_ENABLED="true", TRACING_SERVICE_NAME="billing")))


def test_parse_traceparent_validation() -> None:
    parsed = parse_traceparent(_VALID_TRACEPARENT.upper())
    assert parsed == TraceContext(
        trace_id=_VALID_TRACE_ID, span_id=_VALID_SPAN_ID, trace_flags="01", version="00"
    )
    assert parsed.to_traceparent() == _VALID_TRACEPARENT

    assert parse_traceparent(None) is None
    assert parse_traceparent("") is None
    assert parse_traceparent("invalid") is None
    assert parse_traceparent(f"ff-{_VALID_TRACE_ID}-{_VALID_SPAN_ID}-01") is None
    assert parse_traceparent(f"00-{'0' * 32}-{_VALID_SPAN_ID}-01") is None
    assert parse_traceparent(f"00-{_VALID_TRACE_ID}-{'0' * 16}-01") is None


async def test_kernel_traceparent_extraction_and_httpclient_injection() -> None:
    tracer = RecordingTracer()

    def web_routes(r: Router) -> None:
        async def proxy(_req: Request) -> Response:
            ctx = current_trace_context()
            await Client().get("https://downstream.example.test/items")
            await Client().get(
                "https://downstream.example.test/explicit",
                headers={"traceparent": "00-11111111111111111111111111111111-2222222222222222-01"},
            )
            return json_response(
                {
                    "trace_id": ctx.trace_id if ctx else None,
                    "active": active_traceparent(),
                }
            )

        r.get("/proxy", proxy)

    app = App(Options(env=_test_env(), routes=Routes(web=web_routes), tracer=tracer))
    with HttpFake() as fake:
        fake.fake("*downstream.example.test/*", HttpFake.response(status=200, json={"ok": True}))
        async with TestClient(app) as client:
            resp = await client.get("/proxy", headers={"traceparent": _VALID_TRACEPARENT})
            assert resp.status_code == 200
            assert resp.json() == {
                "trace_id": _VALID_TRACE_ID,
                "active": _VALID_TRACEPARENT,
            }

            # Verify outbound httpclient injected incoming traceparent and preserved explicit one.
            recorded = fake.recorded()
            assert len(recorded) == 2
            assert recorded[0][0].headers.get("traceparent") == _VALID_TRACEPARENT
            assert (
                recorded[1][0].headers.get("traceparent")
                == "00-11111111111111111111111111111111-2222222222222222-01"
            )

            # Without incoming traceparent, no header is fabricated.
            resp2 = await client.get("/proxy")
            assert resp2.status_code == 200
            assert resp2.json() == {"trace_id": None, "active": None}
            assert "traceparent" not in fake.recorded()[2][0].headers

    http_spans = tracer.find("http.request")
    assert http_spans[0].trace_id == _VALID_TRACE_ID
    assert http_spans[0].parent_span_id == _VALID_SPAN_ID
    assert http_spans[1].trace_id is None
    assert http_spans[1].parent_span_id is None


async def test_ignore_incoming_traceparent_headers_config() -> None:
    tracer = RecordingTracer()

    def web_routes(r: Router) -> None:
        async def check(_req: Request) -> Response:
            await Client().get("https://downstream.example.test/ignored")
            return json_response({"ctx": current_trace_context() is not None})

        r.get("/check", check)

    app = App(
        Options(
            env=_test_env(),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, tracing=dataclasses.replace(cfg.tracing, ignore_incoming_headers=True)
            ),
            routes=Routes(web=web_routes),
            tracer=tracer,
        )
    )
    with HttpFake() as fake:
        fake.fake("*downstream.example.test/*", HttpFake.response(status=200, json={"ok": True}))
        async with TestClient(app) as client:
            resp = await client.get("/check", headers={"traceparent": _VALID_TRACEPARENT})
            assert resp.status_code == 200
            assert resp.json() == {"ctx": False}
            assert "traceparent" not in fake.recorded()[0][0].headers

    http_spans = tracer.find("http.request")
    assert len(http_spans) == 1
    assert http_spans[0].trace_id is None
    assert http_spans[0].parent_span_id is None


# ---------------------------------------------------------------------------
# 3. MiddlewareStacks.reverb
# ---------------------------------------------------------------------------


async def test_middleware_stacks_reverb_and_reverb_start_wiring() -> None:
    stacks = MiddlewareStacks()
    assert stacks.for_name("reverb") is stacks.reverb

    app = App(
        Options(
            middleware=lambda m: m.reverb.append(TrustHosts(("ws.allowed.test",), env="production"))
        )
    )
    asgi = build_reverb_asgi_app(app, ws_path="/ws")

    async def _noop_receive() -> dict[str, Any]:
        return {"type": "websocket.connect"}

    rejected: list[dict[str, Any]] = []

    async def _capture_send(msg: dict[str, Any]) -> None:
        rejected.append(msg)

    try:
        await asgi(
            {
                "type": "websocket",
                "path": "/ws",
                "headers": [(b"host", b"evil.test")],
                "scheme": "ws",
                "client": ("127.0.0.1", 12345),
            },
            _noop_receive,
            _capture_send,
        )
        assert rejected == [{"type": "websocket.close", "code": 1008}]
    finally:
        await app.close()


# ---------------------------------------------------------------------------
# 4. PreventStaleDatabaseReads middleware & DB.use_writer()
# ---------------------------------------------------------------------------


async def test_prevent_stale_database_reads_pins_primary_within_window(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="positive finite"):
        PreventStaleDatabaseReads(window=0)
    with pytest.raises(ValueError, match="positive finite"):
        PreventStaleDatabaseReads(window=float("nan"))

    primary_path = tmp_path / "primary.db"
    replica_path = tmp_path / "replica.db"
    primary_eng = create_async_engine(f"sqlite+aiosqlite:///{primary_path}")
    replica_eng = create_async_engine(f"sqlite+aiosqlite:///{replica_path}")

    # Seed distinct values in primary vs replica so we can tell which engine served a SELECT.
    db = DB(primary_eng, get_dialect("sqlite"), read_engines=(replica_eng,), sticky=True)
    try:
        async with primary_eng.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE items (name TEXT)")
            await conn.exec_driver_sql("INSERT INTO items (name) VALUES ('from-primary')")
        async with replica_eng.begin() as conn:
            await conn.exec_driver_sql("CREATE TABLE items (name TEXT)")
            await conn.exec_driver_sql("INSERT INTO items (name) VALUES ('from-replica')")

        def web_routes(r: Router) -> None:
            async def read_item(req: Request) -> Response:
                val = await req.app.db.scalar("SELECT name FROM items LIMIT 1")
                return json_response({"source": val})

            async def write_item(req: Request) -> Response:
                await req.app.db.exec("UPDATE items SET name = 'from-primary'")
                return json_response({"written": True})

            async def force_primary(req: Request) -> Response:
                req.app.db.use_writer()
                val = await req.app.db.scalar("SELECT name FROM items LIMIT 1")
                return json_response({"source": val})

            r.get("/item", read_item)
            r.post("/item", write_item)
            r.get("/force", force_primary)

        app = App(
            Options(
                env=_test_env(),
                db=db,
                routes=Routes(web=web_routes),
                middleware=lambda m: m.web.append(PreventStaleDatabaseReads(window=5.0)),
            )
        )

        async with TestClient(app) as client:
            # Freeze at a sub-millisecond timestamp >= 500us so rounding upward would
            # place the cookie timestamp in the future relative to immediate reads.
            client.freeze_time(datetime(2026, 1, 1, 0, 0, 0, 900, tzinfo=UTC))

            # Before any write, GET routes to the replica.
            r0 = await client.get("/item")
            assert r0.json() == {"source": "from-replica"}

            # Explicit db.use_writer() pins reads to primary for the current request.
            r_force = await client.get("/force")
            assert r_force.json() == {"source": "from-primary"}

            # Malformed sticky cookie is ignored safely.
            r_bad = await client.get("/item", headers={"Cookie": "karu_db_sticky=not-a-float"})
            assert r_bad.json() == {"source": "from-replica"}

            # Perform a write -> sets sticky cookie.
            w = await client.post("/item")
            assert w.status_code == 200
            assert "karu_db_sticky" in w.cookies

            # Immediate follow-up GET at t=0 (same frozen timestamp) reads from primary.
            r_immediate = await client.get("/item")
            assert r_immediate.json() == {"source": "from-primary"}

            # Subsequent GET within the 5s window reads from primary.
            client.travel(timedelta(seconds=3))
            r1 = await client.get("/item")
            assert r1.json() == {"source": "from-primary"}

            # After the 5s window expires, GET returns to the replica.
            client.travel(timedelta(seconds=4))
            r2 = await client.get("/item")
            assert r2.json() == {"source": "from-replica"}
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# 5. karu.strings.plural() & karu.strings.singular()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("singular_form", "plural_form"),
    [
        ("post", "posts"),
        ("category", "categories"),
        ("day", "days"),
        ("box", "boxes"),
        ("bus", "buses"),
        ("buzz", "buzzes"),
        ("quiz", "quizzes"),
        ("match", "matches"),
        ("dish", "dishes"),
        ("address", "addresses"),
        ("alias", "aliases"),
        ("bonus", "bonuses"),
        ("virus", "viruses"),
        ("database", "databases"),
        ("response", "responses"),
        ("course", "courses"),
        ("case", "cases"),
        ("house", "houses"),
        ("size", "sizes"),
        ("prize", "prizes"),
        ("status", "statuses"),
        ("person", "people"),
        ("child", "children"),
        ("leaf", "leaves"),
        ("blog_post", "blog_posts"),
        ("user_category", "user_categories"),
        ("BlogPost", "BlogPosts"),
        ("Category", "Categories"),
        ("POST", "POSTS"),
        ("data", "data"),
        ("sheep", "sheep"),
    ],
)
def test_str_plural_and_singular(singular_form: str, plural_form: str) -> None:
    assert karu.strings.plural(singular_form) == plural_form
    assert karu.strings.singular(plural_form) == singular_form


def test_str_plural_count_and_edge_cases() -> None:
    assert karu.strings.plural("post", 1) == "post"
    assert karu.strings.plural("posts", 1) == "post"
    assert karu.strings.plural("post", -1) == "post"
    assert karu.strings.plural("post", 0) == "posts"
    assert karu.strings.plural("post", 2) == "posts"
    assert karu.strings.plural("") == ""
    assert karu.strings.singular("") == ""
    assert karu.strings.singular("a") == "a"
