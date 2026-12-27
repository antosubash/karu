"""Tests for per-App Prometheus /metrics and OpenTelemetry / RecordingTracer instrumentation."""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import threading
from collections.abc import Generator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool, StaticPool

import karu
from karu import App, MetricsConfig, OpenAPIConfig, Options, Routes, StartupError
from karu.config.env import Env
from karu.db import DB
from karu.db.dialect import get_dialect
from karu.httpclient import Client
from karu.metrics import PROMETHEUS_CONTENT_TYPE, MetricsRegistry
from karu.queue import Worker
from karu.routing import Router
from karu.testing import HttpFake, RecordedSpan, RecordingTracer, TestClient
from karu.tracing import OTelConfig, OTelTracer
from karu.web import Request, Response, json_response, text


def _test_env(**overrides: str) -> Env:
    base = {
        "APP_ENV": "testing",
        "APP_URL": "http://testserver",
        "DB_URL": "sqlite+aiosqlite:///:memory:",
        "QUEUE_DRIVER": "memory",
    }
    base.update(overrides)
    return Env(base)


@dataclass
class _EmailJob:
    recipient: str
    should_fail: bool = False

    async def handle(self) -> None:
        if self.should_fail:
            raise RuntimeError("smtp boom")


# ---------------------------------------------------------------------------
# 1. Prometheus registry & text exposition unit tests
# ---------------------------------------------------------------------------


def test_metrics_registry_exposition_format_and_escaping() -> None:
    reg = MetricsRegistry()
    counter = reg.counter(
        "demo_requests_total", 'Total "demo"\nrequests \\ count', ("route", "msg")
    )
    counter.inc(2, route="/items/{id}", msg='line1\n"quoted"\\slash')

    gauge = reg.gauge("demo_in_flight", "Current in-flight operations")
    gauge.inc(3)
    gauge.dec(1)
    assert gauge.value() == 2.0

    hist = reg.histogram(
        "demo_latency_seconds",
        "Request latency",
        label_names=("method",),
        buckets=(0.1, 0.5, 1.0),
    )
    hist.observe(0.05, method="GET")
    hist.observe(0.4, method="GET")
    hist.observe(2.0, method="GET")

    rendered = reg.render()
    assert '# HELP demo_requests_total Total "demo"\\nrequests \\\\ count' in rendered
    assert "# TYPE demo_requests_total counter" in rendered
    assert (
        'demo_requests_total{route="/items/{id}",msg="line1\\n\\"quoted\\"\\\\slash"} 2' in rendered
    )
    assert "# TYPE demo_in_flight gauge" in rendered
    assert "demo_in_flight 2" in rendered
    assert "# TYPE demo_latency_seconds histogram" in rendered
    assert 'demo_latency_seconds_bucket{method="GET",le="0.1"} 1' in rendered
    assert 'demo_latency_seconds_bucket{method="GET",le="0.5"} 2' in rendered
    assert 'demo_latency_seconds_bucket{method="GET",le="1"} 2' in rendered
    assert 'demo_latency_seconds_bucket{method="GET",le="+Inf"} 3' in rendered
    assert 'demo_latency_seconds_sum{method="GET"} 2.45' in rendered
    assert 'demo_latency_seconds_count{method="GET"} 3' in rendered

    with pytest.raises(ValueError, match="non-negative"):
        counter.inc(-1, route="/", msg="x")


# ---------------------------------------------------------------------------
# 2. /metrics endpoint: opt-in default, auth, OpenAPI exclusion, isolation
# ---------------------------------------------------------------------------


async def test_metrics_endpoint_opt_in_default_returns_404() -> None:
    app = App(Options(env=_test_env()))
    assert app.metrics is None
    async with TestClient(app) as client:
        resp = await client.get("/metrics")
        assert resp.status_code == 404


async def test_metrics_endpoint_bearer_auth_and_openapi_exclusion() -> None:
    def web_routes(r: Router) -> None:
        async def ping(_req: Request) -> Response:
            return text("pong")

        r.get("/ping", ping)

    app = App(
        Options(
            env=_test_env(),
            routes=Routes(web=web_routes),
            metrics=MetricsConfig(auth_token="secret-scrape-token"),
            openapi=OpenAPIConfig(title="Metrics API"),
        )
    )
    async with TestClient(app) as client:
        unauth = await client.get("/metrics")
        assert unauth.status_code == 401
        assert unauth.headers.get("www-authenticate") == "Bearer"

        wrong = await client.get("/metrics", headers={"Authorization": "Bearer wrong-token"})
        assert wrong.status_code == 401

        ok = await client.get("/metrics", headers={"Authorization": "Bearer secret-scrape-token"})
        assert ok.status_code == 200
        assert ok.headers.get("content-type") == PROMETHEUS_CONTENT_TYPE

        spec = await client.get("/openapi.json")
        assert spec.status_code == 200
        assert "/metrics" not in spec.json()["paths"]


async def test_metrics_http_route_cardinality_and_multi_app_isolation() -> None:
    def web_routes(r: Router) -> None:
        async def show_user(req: Request) -> Response:
            return json_response({"id": req.path_value("id")})

        r.get("/users/{id}", show_user)

    app_a = App(Options(env=_test_env(), routes=Routes(web=web_routes), metrics=MetricsConfig()))
    app_b = App(Options(env=_test_env(), routes=Routes(web=web_routes), metrics=MetricsConfig()))

    async with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
        for uid in ("1", "2", "999"):
            res = await client_a.get(f"/users/{uid}")
            assert res.status_code == 200
        missing = await client_a.get("/does-not-exist/abc/123")
        assert missing.status_code == 404

        metrics_a = (await client_a.get("/metrics")).text
        metrics_b = (await client_b.get("/metrics")).text

        assert 'karu_http_requests_total{method="GET",route="/users/{id}",status="200"} 3' in (
            metrics_a
        )
        assert 'karu_http_requests_total{method="GET",route="unmatched",status="404"} 1' in (
            metrics_a
        )
        assert "/users/1" not in metrics_a
        assert "/users/999" not in metrics_a
        assert "/does-not-exist" not in metrics_a
        assert "karu_http_request_duration_seconds_count" in metrics_a
        assert "karu_http_requests_in_flight" in metrics_a

        # App B must remain isolated from App A's traffic.
        assert "/users/{id}" not in metrics_b
        assert "unmatched" not in metrics_b


# ---------------------------------------------------------------------------
# 3. DB pool & Queue metrics
# ---------------------------------------------------------------------------


async def test_metrics_db_pool_and_null_or_static_pool_safety() -> None:
    app = App(Options(env=_test_env(), metrics=MetricsConfig()))
    async with TestClient(app) as client:
        # Touch DB so SQLite :memory: AsyncAdaptedQueuePool is initialized.
        val = await app.db.scalar("SELECT 1")
        assert val == 1

        body = (await client.get("/metrics")).text
        assert 'karu_db_pool_size{connection="primary"} 1' in body
        assert 'karu_db_pool_checked_out{connection="primary"} 0' in body
        assert 'karu_db_pool_overflow{connection="primary"} 0' in body

    # Verify StaticPool and NullPool do not raise during scrape.
    for pool_cls in (StaticPool, NullPool):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=pool_cls)
        db = DB(engine, get_dialect("sqlite"))
        app_pool = App(Options(env=_test_env(), db=db, metrics=MetricsConfig()))
        try:
            async with TestClient(app_pool) as client:
                resp = await client.get("/metrics")
                assert resp.status_code == 200
        finally:
            await db.close()


async def test_metrics_queue_jobs_and_depth() -> None:
    app = App(
        Options(
            env=_test_env(QUEUE_DRIVER="memory"),
            jobs=(_EmailJob,),
            metrics=MetricsConfig(),
        )
    )
    async with TestClient(app) as client:
        await app.queue.dispatch(_EmailJob(recipient="a@example.com"), queue="emails")
        await app.queue.dispatch(
            _EmailJob(recipient="b@example.com", should_fail=True), queue="emails"
        )

        # Before worker runs, queue depth should be 2 and dispatched count should be 2.
        before = (await client.get("/metrics")).text
        assert 'karu_queue_jobs_total{queue="emails",status="dispatched"} 2' in before
        assert 'karu_queue_depth{queue="emails"} 2' in before

        # Run worker until empty (exhaust retries for failing job: max_tries=3).
        worker = Worker(app.queue, queues=("emails",), stop_when_empty=True)
        await worker.run()
        # Process retries by advancing clock or running failing job with max_tries=1.
        await app.queue.use("memory").clear("emails")

        # Dispatch a single-try failing job so it fails immediately.
        @dataclass
        class _FailOnceJob:
            tries = 1

            async def handle(self) -> None:
                raise RuntimeError("hard failure")

        app.queue.register_job(_FailOnceJob)
        await app.queue.dispatch(_FailOnceJob(), queue="alerts")
        await Worker(app.queue, queues=("alerts",), stop_when_empty=True).run()

        after = (await client.get("/metrics")).text
        assert 'karu_queue_jobs_total{queue="emails",status="processed"} 1' in after
        assert 'karu_queue_jobs_total{queue="alerts",status="failed"} 1' in after
        assert 'karu_queue_depth{queue="alerts"} 0' in after


# ---------------------------------------------------------------------------
# 4. RecordingTracer + karu.tracing.start() + automatic spans
# ---------------------------------------------------------------------------


async def test_recording_tracer_automatic_spans_and_secret_safety() -> None:
    tracer = RecordingTracer()
    assert isinstance(tracer, RecordingTracer)

    def web_routes(r: Router) -> None:
        async def run_flow(req: Request) -> Response:
            async with karu.tracing.start("app.custom", step="db_and_http") as custom_span:
                custom_span.set_attribute("tenant", "acme")
                await req.app.db.exec(
                    "CREATE TABLE IF NOT EXISTS secrets_tbl (id INTEGER PRIMARY KEY, pw TEXT)"
                )
                await req.app.db.exec(
                    "INSERT INTO secrets_tbl (pw) VALUES (:pw)",
                    {"pw": "super-secret-db-password"},
                )
                row = await req.app.db.select_one(
                    "SELECT id FROM secrets_tbl WHERE pw = :pw",
                    {"pw": "super-secret-db-password"},
                )
                client = Client().with_token("bearer-secret-token")
                out = await client.get("https://alice:url-secret-pw@api.example.com/v1/items")
                await req.app.queue.dispatch(_EmailJob(recipient="u@example.com"), queue="mail")
                return json_response({"row": row["id"], "upstream": out.status})

        r.get("/flow/{slug}", run_flow)

    app = App(
        Options(
            env=_test_env(),
            routes=Routes(web=web_routes),
            jobs=(_EmailJob,),
            tracer=tracer,
        )
    )

    with HttpFake() as fake:
        fake.fake("*api.example.com/*", HttpFake.response(status=201, json={"ok": True}))
        async with TestClient(app) as client:
            resp = await client.get("/flow/demo-123")
            assert resp.status_code == 200
            assert resp.json()["upstream"] == 201

            # Also test streaming HTTP client span inside app scope.
            async with (
                app.scope(),
                Client().stream("GET", "https://api.example.com/stream") as stream_resp,
            ):
                assert stream_resp.status == 201

            # Run worker to exercise queue.process span.
            await Worker(app.queue, queues=("mail",), stop_when_empty=True).run()

    # Outside a scope, karu.tracing.start() is a safe no-op.
    async with karu.tracing.start("outside.scope", foo="bar") as noop_span:
        noop_span.set_attribute("ignored", True)

    http_spans = tracer.find("http.request")
    assert len(http_spans) == 1
    assert isinstance(http_spans[0], RecordedSpan)
    assert http_spans[0].attributes["http.request.method"] == "GET"
    assert http_spans[0].attributes["http.route"] == "/flow/{slug}"
    assert http_spans[0].attributes["http.response.status_code"] == 200
    assert http_spans[0].duration_ms is not None

    custom_spans = tracer.find("app.custom")
    assert len(custom_spans) == 1
    assert custom_spans[0].attributes == {"step": "db_and_http", "tenant": "acme"}
    assert custom_spans[0].parent_name == "http.request"

    db_spans = tracer.find("db.query")
    assert [s.attributes["db.operation"] for s in db_spans] == ["CREATE", "INSERT", "SELECT"]
    for s in db_spans:
        assert s.attributes["db.system"] == "sqlite"
        assert "super-secret-db-password" not in str(s.attributes)

    client_spans = tracer.find("http.client")
    assert len(client_spans) == 2
    assert client_spans[0].attributes == {
        "http.request.method": "GET",
        "url.scheme": "https",
        "server.address": "api.example.com",
        "http.response.status_code": 201,
    }
    for s in client_spans:
        serialized = str(s.attributes)
        assert "url-secret-pw" not in serialized
        assert "alice" not in serialized
        assert "bearer-secret-token" not in serialized

    dispatch_spans = tracer.find("queue.dispatch")
    assert len(dispatch_spans) == 1
    job_id = dispatch_spans[0].attributes["messaging.message.id"]
    assert job_id
    assert dispatch_spans[0].attributes == {
        "messaging.system": "karu",
        "messaging.destination.name": "mail",
        "messaging.message.id": job_id,
        "karu.job.name": f"{_EmailJob.__module__}.{_EmailJob.__qualname__}",
    }

    process_spans = tracer.find("queue.process")
    assert len(process_spans) == 1
    assert process_spans[0].attributes == {
        "messaging.system": "karu",
        "messaging.destination.name": "mail",
        "messaging.message.id": job_id,
        "karu.job.name": f"{_EmailJob.__module__}.{_EmailJob.__qualname__}",
    }


# ---------------------------------------------------------------------------
# 5. OTelTracer adapter (missing extra, duck-typed provider, and real OTel if installed)
# ---------------------------------------------------------------------------


def test_otel_config_missing_extra_raises_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    real_import = importlib.import_module

    def _missing_otel(name: str, package: str | None = None) -> Any:
        if name.startswith("opentelemetry"):
            raise ModuleNotFoundError(f"No module named {name!r}")
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _missing_otel)

    with pytest.raises(ImportError, match=r"karu\[otel\]"):
        OTelTracer.from_config(OTelConfig(service_name="billing"))

    with pytest.raises(StartupError, match=r"karu\[otel\]"):
        App(Options(env=_test_env(), tracer=OTelConfig(service_name="billing")))


async def test_otel_tracer_adapter_with_duck_typed_provider_and_lifespan_shutdown() -> None:
    recorded: list[tuple[str, dict[str, Any], list[str]]] = []
    events: list[str] = []

    class _FakeSpan:
        def __init__(self, name: str, attrs: dict[str, Any]) -> None:
            self.name = name
            self.attrs = dict(attrs)
            self.excs: list[str] = []

        def set_attribute(self, key: str, value: Any) -> None:
            self.attrs[key] = value

        def add_event(self, _name: str, attributes: dict[str, str]) -> None:
            self.excs.append(attributes["exception.type"])

    class _FakeInnerTracer:
        @contextlib.contextmanager
        def start_as_current_span(
            self, name: str, attributes: dict[str, Any] | None = None
        ) -> Generator[_FakeSpan]:
            span = _FakeSpan(name, attributes or {})
            try:
                yield span
            finally:
                recorded.append((span.name, span.attrs, span.excs))

    class _FakeProvider:
        def get_tracer(self, name: str, version: str | None = None) -> _FakeInnerTracer:
            events.append(f"get_tracer:{name}")
            return _FakeInnerTracer()

        def force_flush(self, timeout_millis: int = 5000) -> bool:
            events.append(f"force_flush:{timeout_millis}")
            return True

        def shutdown(self) -> None:
            events.append("shutdown")

    def web_routes(r: Router) -> None:
        async def boom(_req: Request) -> Response:
            raise ValueError("expected error")

        r.get("/boom", boom)

    otel_tracer = OTelTracer(provider=_FakeProvider())
    app = App(Options(env=_test_env(), routes=Routes(web=web_routes), tracer=otel_tracer))

    async with TestClient(app) as client:
        resp = await client.get("/boom")
        assert resp.status_code == 500

    assert any(name == "http.request" for name, _, _ in recorded)
    req_span = next(entry for entry in recorded if entry[0] == "http.request")
    assert req_span[1]["http.request.method"] == "GET"
    assert req_span[1]["http.route"] == "/boom"
    assert req_span[1]["http.response.status_code"] == 500
    assert req_span[2] == ["ValueError"]
    assert "get_tracer:karu" in events
    assert any(e.startswith("force_flush:") for e in events)
    # The app was given this tracer: something else may still use it.
    assert "shutdown" not in events


@pytest.mark.skipif(
    importlib.util.find_spec("opentelemetry") is None
    or importlib.util.find_spec("opentelemetry.sdk.trace") is None,
    reason="opentelemetry-sdk not installed in dev environment",
)
async def test_otel_tracer_with_real_sdk_in_memory_exporter() -> None:
    trace_mod = importlib.import_module("opentelemetry.sdk.trace")
    export_mod = importlib.import_module("opentelemetry.sdk.trace.export")
    mem_mod = importlib.import_module("opentelemetry.sdk.trace.export.in_memory_span_exporter")

    exporter = mem_mod.InMemorySpanExporter()
    provider = trace_mod.TracerProvider()
    provider.add_span_processor(export_mod.SimpleSpanProcessor(exporter))

    def web_routes(r: Router) -> None:
        async def ok(_req: Request) -> Response:
            return text("ok")

        r.get("/hello", ok)

    app = App(
        Options(
            env=_test_env(),
            routes=Routes(web=web_routes),
            tracer=OTelTracer(provider=provider),
        )
    )
    async with TestClient(app) as client:
        resp = await client.get("/hello")
        assert resp.status_code == 200

    finished = exporter.get_finished_spans()
    assert any(s.name == "http.request" for s in finished)


@pytest.mark.integration
async def test_a_tracing_endpoint_receives_the_spans_of_the_app() -> None:
    received: list[tuple[str, str | None, bytes]] = []

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, self.headers["X-Team"], body))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            """Keep the request log out of the test output."""

    async def ok(_req: Request) -> Response:
        return text("ok")

    with HTTPServer(("127.0.0.1", 0), Collector) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            config = OTelConfig(
                service_name="billing",
                otlp_endpoint=f"http://127.0.0.1:{server.server_port}/v1/traces",
                headers={"X-Team": "payments"},
            )
            routes = Routes(web=lambda r: r.get("/hello", ok))
            app = App(Options(env=_test_env(), routes=routes, tracer=config))
            async with TestClient(app) as client:
                assert (await client.get("/hello")).status_code == 200
        finally:
            server.shutdown()
            thread.join()

    # Stopping the app sends the spans that are still waiting.
    assert received
    assert {(path, team) for path, team, _ in received} == {("/v1/traces", "payments")}
    sent = b"".join(body for _, _, body in received)
    assert b"http.request" in sent
    assert b"billing" in sent


def test_metrics_number_precision_and_registry_validation_boundaries() -> None:
    reg = MetricsRegistry()
    counter = reg.counter("big_total", "Large counter")
    counter.inc(1_000_001)
    assert "big_total 1000001\n" in reg.render()

    with pytest.raises(ValueError, match="non-negative finite"):
        counter.inc(float("inf"))
    with pytest.raises(ValueError, match="non-negative finite"):
        counter.inc(-1.0)

    hist = reg.histogram("precise_hist", "Precise sum", buckets=(1.0, 100000.0))
    hist.observe(123456.78)
    assert "precise_hist_sum 123456.78\n" in reg.render()

    with pytest.raises(ValueError, match="Invalid Prometheus metric name"):
        reg.counter("bad\n", "x")
    with pytest.raises(ValueError, match="Invalid Prometheus label name"):
        reg.counter("bad_lbl_nl", "x", label_names=("lbl\n",))
    with pytest.raises(ValueError, match="Invalid Prometheus label name"):
        reg.counter("bad_lbl", "x", label_names=("__reserved",))
    with pytest.raises(ValueError, match="reserved"):
        reg.histogram("bad_le", "x", label_names=("le",))
    with pytest.raises(ValueError, match="Duplicate"):
        reg.counter("dup_lbl", "x", label_names=("a", "a"))
    with pytest.raises(ValueError, match="at least one"):
        reg.histogram("empty_b", "x", buckets=())
    with pytest.raises(ValueError, match="finite"):
        reg.histogram("inf_b", "x", buckets=(1.0, float("inf")))
    with pytest.raises(ValueError, match="incompatible signature"):
        reg.gauge("big_total", "Wrong type")


async def test_metrics_config_validation_custom_path_disabled_and_method_cardinality() -> None:
    with pytest.raises(ValueError, match="auth_token"):
        MetricsConfig(auth_token="")
    with pytest.raises(ValueError, match="auth_token"):
        MetricsConfig(auth_token="   ")
    with pytest.raises(ValueError, match="path"):
        MetricsConfig(path="", enabled=True)

    cfg = MetricsConfig(auth_token="super-secret-token")
    assert "super-secret-token" not in repr(cfg)

    disabled_app = App(Options(env=_test_env(), metrics=MetricsConfig(enabled=False)))
    assert disabled_app.metrics is None
    async with TestClient(disabled_app) as client:
        assert (await client.get("/metrics")).status_code == 404

    custom_app = App(Options(env=_test_env(), metrics=MetricsConfig(path="/custom-metrics")))
    async with TestClient(custom_app) as client:
        assert (await client.get("/metrics")).status_code == 404
        assert (await client.request("BOGUS_1", "/nope")).status_code == 404
        assert (await client.request("BOGUS_2", "/nope")).status_code == 404
        scrape = await client.get("/custom-metrics")
        assert scrape.status_code == 200
        assert 'method="OTHER",route="unmatched",status="404"} 2' in scrape.text
        assert "BOGUS_1" not in scrape.text
        assert "BOGUS_2" not in scrape.text


async def test_queue_bulk_preserves_atomicity_with_tracing_and_sync_failure_metrics() -> None:
    @dataclass
    class _BulkJob:
        item: int

        async def handle(self) -> None:
            pass

    @dataclass
    class _FailSyncJob:
        async def handle(self) -> None:
            raise RuntimeError("sync boom")

    class _SpyBulkDriver:
        def __init__(self) -> None:
            self.bulk_calls: list[int] = []
            self.push_calls: int = 0

        async def push(self, envelope: Any) -> None:
            self.push_calls += 1

        async def bulk(self, envelopes: list[Any]) -> None:
            self.bulk_calls.append(len(envelopes))

    spy = _SpyBulkDriver()
    tracer = RecordingTracer()
    app = App(
        Options(
            env=_test_env(),
            tracer=tracer,
            metrics=MetricsConfig(),
            jobs=(_BulkJob, _FailSyncJob),
            queue_connections={"spy": spy},
        )
    )
    async with app:
        await app.queue.bulk([_BulkJob(1), _BulkJob(2), _BulkJob(3)], connection="spy")
        assert spy.bulk_calls == [3]
        assert spy.push_calls == 0
        dispatch_spans = tracer.find("queue.dispatch")
        assert len(dispatch_spans) == 1
        assert dispatch_spans[0].attributes["messaging.batch.message_count"] == 3

        with pytest.raises(RuntimeError, match="sync boom"):
            await app.queue.dispatch(_FailSyncJob(), connection="sync")

        from karu.queue.contracts import JobEnvelope, UnknownJobError
        from karu.queue.worker import execute_envelope

        bad_env = JobEnvelope(
            id="bad-1",
            job_name="nonexistent.Job",
            payload={},
            queue="default",
            attempts=1,
            max_tries=1,
            timeout=30.0,
            backoff=(0.0,),
            created_at=0.0,
        )
        with pytest.raises(UnknownJobError):
            await execute_envelope(
                app.queue, bad_env, driver=None, receipt_id=None, connection="sync", rethrow=True
            )

        with pytest.raises(RuntimeError, match="sync boom"):
            await app.queue.bulk([_FailSyncJob(), _BulkJob(99)], connection="sync")

        assert app.metrics is not None
        rendered = app.metrics.render()
        assert 'karu_queue_jobs_total{queue="default",status="dispatched"} 6' in rendered
        assert 'karu_queue_jobs_total{queue="default",status="failed"} 3' in rendered


def test_otel_config_boundaries_repr_redaction_and_startup_no_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = OTelConfig(service_name="svc", headers={"Authorization": "Bearer topsecret"})
    assert "topsecret" not in repr(cfg)

    with pytest.raises(ValueError, match="service_name"):
        OTelConfig(service_name="  ").validate()
    for bad_ratio in (-0.1, 1.1, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="sample_ratio"):
            OTelConfig(sample_ratio=bad_ratio).validate()

    with pytest.raises(ValueError, match="requires either"):
        OTelTracer()
    with pytest.raises(ValueError, match="not both"):
        OTelTracer(provider=object(), config=cfg)

    called = False

    def _boom_from_config(_cfg: OTelConfig) -> Any:
        nonlocal called
        called = True
        raise AssertionError("should not build provider when other boot errors exist")

    monkeypatch.setattr(
        OTelTracer, "from_config", classmethod(lambda _cls, c: _boom_from_config(c))
    )

    def bad_routes(r: Router) -> None:
        async def h(_req: Request) -> Response:
            return text("ok")

        r.get("/dup", h)
        r.get("/dup", h)

    with pytest.raises(StartupError):
        App(Options(env=_test_env(), routes=Routes(web=bad_routes), tracer=cfg))
    assert not called


async def test_otel_span_error_status_no_duplicate_exc_and_single_flush() -> None:
    flushes = 0
    statuses: list[tuple[Any, str]] = []
    recorded_excs: list[str] = []

    class _Span:
        def set_attribute(self, key: str, value: Any) -> None:
            pass

        def add_event(self, _name: str, attributes: dict[str, str]) -> None:
            recorded_excs.append(attributes["exception.message"])

        def set_status(self, status: Any, description: str = "") -> None:
            statuses.append((status, description))

    class _InnerTracer:
        @contextlib.contextmanager
        def start_as_current_span(self, _name: str, **_kwargs: Any) -> Any:
            yield _Span()

    class _Provider:
        def get_tracer(self, _name: str, _version: str | None = None) -> _InnerTracer:
            return _InnerTracer()

        def force_flush(self, _timeout_millis: int = 5000) -> bool:
            nonlocal flushes
            flushes += 1
            return True

        def shutdown(self) -> None:
            pass

    tracer = OTelTracer(provider=_Provider())
    err = RuntimeError("once")
    with pytest.raises(RuntimeError, match="once"):
        async with tracer.start_span("op") as span:
            span.record_exception(err)
            raise err
    assert len(recorded_excs) == 1
    assert len(statuses) == 1

    # Distinct sequential exceptions within one span are all recorded (no id() reuse drop).
    recorded_excs.clear()
    async with tracer.start_span("multi_exc") as span:
        for idx in range(2):
            try:
                raise ValueError(f"err-{idx}")
            except ValueError as exc:
                span.record_exception(exc)
    assert recorded_excs == ["err-0", "err-1"]

    def web_routes(r: Router) -> None:
        async def fail500(_req: Request) -> Response:
            return text("err", status=500)

        async def boom500(_req: Request) -> Response:
            raise ValueError("exact failure reason")

        r.get("/fail500", fail500)
        r.get("/boom500", boom500)

    app = App(Options(env=_test_env(), routes=Routes(web=web_routes), tracer=tracer))
    async with TestClient(app) as client:
        statuses.clear()
        assert (await client.get("/missing")).status_code == 404
        assert statuses == []

        assert (await client.get("/boom500")).status_code == 500
        assert [(getattr(code, "name", code), desc) for code, desc in statuses] == [
            ("ERROR", "exact failure reason")
        ]

        statuses.clear()
        assert (await client.get("/fail500")).status_code == 500
        assert [(getattr(code, "name", code), desc) for code, desc in statuses] == [
            ("ERROR", "HTTP 500")
        ]
    assert flushes == 1


async def test_worker_deserialize_driver_crash_counts_failure_once() -> None:
    from karu.queue.contracts import JobEnvelope
    from karu.queue.worker import Worker

    bad_env = JobEnvelope(
        id="crash-1",
        job_name="missing.Job",
        payload={},
        queue="default",
        attempts=1,
        max_tries=1,
        timeout=30.0,
        backoff=(0.0,),
        unknown_since=1.0,
        created_at=0.0,
    )

    class _CrashingFailDriver:
        def __init__(self) -> None:
            self._served = False
            self.fail_calls = 0

        async def push(self, envelope: Any) -> None:
            pass

        async def pop(self, queue: str, timeout: float = 0.0) -> Any:
            if self._served:
                return None
            self._served = True
            return ("rcpt-1", bad_env)

        async def ack(self, receipt_id: str) -> None:
            pass

        async def release(self, receipt_id: str, envelope: Any, delay: float = 0.0) -> None:
            pass

        async def fail(
            self,
            receipt_id: str,
            envelope: Any,
            exc: BaseException,
            *,
            connection: str = "default",
        ) -> None:
            self.fail_calls += 1
            raise RuntimeError("driver fail crash")

        async def failed_jobs(self, *, limit: int = 100) -> list[dict[str, Any]]:
            return []

        async def find_failed(self, fail_id: str) -> dict[str, Any] | None:
            return None

        async def forget_failed(self, fail_id: str) -> bool:
            return False

        async def flush_failed(self) -> int:
            return 0

    crashing_driver = _CrashingFailDriver()
    app = App(
        Options(
            env=_test_env(),
            metrics=MetricsConfig(),
            queue_connections={"crash": crashing_driver},
        )
    )
    async with app:
        worker = Worker(app.queue, connection="crash", queues=("default",), once=True)
        await worker.run()
        assert crashing_driver.fail_calls >= 1
        assert app.metrics is not None
        rendered = app.metrics.render()
        assert 'karu_queue_jobs_total{queue="default",status="failed"} 1' in rendered


async def test_observability_boundary_helpers_and_pending_count_collector() -> None:
    from karu.tracing.context import extract_sql_operation, extract_url_span_attrs

    assert extract_sql_operation("/* comment */ -- line\n  select * from users") == "SELECT"
    assert extract_sql_operation("UNKNOWN_VERB foo") == "QUERY"
    assert extract_url_span_attrs("get", "/relative/path") == {"http.request.method": "GET"}

    reg = MetricsRegistry()
    hist = reg.histogram("nan_hist", "NaN ignored", buckets=(1.0,))
    hist.observe(float("nan"))
    assert "nan_hist_count" not in reg.render()
    gauge = reg.gauge("special_gauge", "Special floats")
    gauge.set(float("inf"))
    assert "special_gauge +Inf\n" in reg.render()

    class _PendingOnlyDriver:
        async def push(self, envelope: Any) -> None:
            pass

        async def pending_count(self, queue: str = "default") -> int:
            return 7 if queue == "default" else 0

    app = App(
        Options(
            env=_test_env(QUEUE_DRIVER="pending_only"),
            metrics=MetricsConfig(),
            queue_connections={"pending_only": _PendingOnlyDriver()},
        )
    )
    async with app:
        _ = app.queue
        assert app.metrics is not None
        rendered = await app.metrics.render_async()
        assert 'karu_queue_depth{queue="default"} 7\n' in rendered
        app.queue.default_queue = "main"
        assert 'karu_queue_depth{queue="main"} 0\n' in await app.metrics.render_async()


async def test_telemetry_tracer_reexported_from_karu_tracing() -> None:
    import karu.tracing as tracing_mod
    from karu._internal.protocols import (
        TelemetrySpan as InternalTelemetrySpan,
    )
    from karu._internal.protocols import (
        TelemetryTracer as InternalTelemetryTracer,
    )
    from karu.tracing import RecordingTracer, TelemetrySpan, TelemetryTracer

    assert "TelemetrySpan" in tracing_mod.__all__
    assert "TelemetryTracer" in tracing_mod.__all__
    assert TelemetrySpan is InternalTelemetrySpan
    assert TelemetryTracer is InternalTelemetryTracer

    tracer: TelemetryTracer = RecordingTracer()
    app = App(Options(env=_test_env(), tracer=tracer))
    async with app:
        assert isinstance(app.tracer, TelemetryTracer)
        assert app.tracer is tracer

    default_app = App(Options(env=_test_env()))
    async with default_app:
        assert isinstance(default_app.tracer, TelemetryTracer)
