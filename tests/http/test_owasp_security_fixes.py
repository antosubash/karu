"""Regression tests for OWASP security hardening fixes across Karu core."""

from __future__ import annotations

import contextlib
from dataclasses import replace
from typing import Any

import pydantic
import pytest
from starlette.datastructures import Headers

from karu import App, Options, Routes
from karu._internal.security_log import LogLimit
from karu.config import read_testing_env
from karu.crypt import Encrypter, generate_key
from karu.httpclient import Client
from karu.jsonlib import dumps as karu_json_dumps
from karu.middleware.cors import HandleCORS
from karu.pwa.push_devices import COOKIE_NAME, PushDevice, device_cookie, read_device
from karu.session._cookie_store import CookieSessionStore
from karu.testing import TestClient
from karu.tracing import OTelTracer
from karu.web import Request, Response
from karu.web._ws_origin import allowed_ws_origins, ws_origin_allowed
from karu.web.body import BoundedReceive
from karu.web.websocket import check_websocket_origin


async def _empty_receive() -> dict[str, Any]:
    return {"type": "http.request", "body": b"", "more_body": False}


# ---------------------------------------------------------------------------
# M1: WebSocket Origin ignores non-credentialed CORS origins & rejects duplicate Origin
# ---------------------------------------------------------------------------


def test_ws_origin_ignores_non_credentialed_cors_origins() -> None:
    app_no_creds = App(
        Options(
            env=read_testing_env(
                {
                    "APP_URL": "https://app.example.com",
                    "CORS_ALLOWED_ORIGINS": "https://partner.example",
                }
            )
        )
    )
    assert "https://partner.example" not in allowed_ws_origins(app_no_creds)
    assert not ws_origin_allowed(
        app_no_creds, "https://partner.example", "app.example.com", is_secure=True
    )

    app_with_creds = App(
        Options(
            env=read_testing_env(
                {
                    "APP_URL": "https://app.example.com",
                    "CORS_ALLOWED_ORIGINS": "https://partner.example",
                }
            ),
            configure=lambda cfg, _: replace(cfg, cors=replace(cfg.cors, allow_credentials=True)),
        )
    )
    assert "https://partner.example" in allowed_ws_origins(app_with_creds)
    assert ws_origin_allowed(
        app_with_creds, "https://partner.example", "app.example.com", is_secure=True
    )


async def test_ws_origin_rejects_duplicate_origin_headers() -> None:
    app = App(Options(env=read_testing_env({"APP_URL": "https://app.example.com"})))
    closed: list[dict[str, Any]] = []

    async def fake_send(msg: dict[str, Any]) -> None:
        closed.append(msg)

    headers = Headers(
        raw=[
            (b"origin", b"https://app.example.com"),
            (b"origin", b"https://evil.example"),
        ]
    )
    ok = await check_websocket_origin(
        app,
        headers,
        "app.example.com",
        is_secure=True,
        send=fake_send,
        limit=LogLimit(),
    )
    assert not ok
    assert closed and closed[0]["type"] == "websocket.close" and closed[0]["code"] == 1008


async def test_cors_rejects_duplicate_origin_headers() -> None:
    app = App(Options(env=read_testing_env()))
    mw = HandleCORS(paths=("/*",), allowed_origins=("https://app.example.com",))
    raw_headers = [
        (b"origin", b"https://app.example.com"),
        (b"origin", b"https://evil.example"),
    ]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/ping",
        "query_string": b"",
        "headers": raw_headers,
    }
    req = Request(
        scope,
        BoundedReceive(_empty_receive, max_bytes=1024),
        app=app,
        headers=Headers(raw=raw_headers),
        ip="127.0.0.1",
        is_secure=True,
        host="app.example.com",
    )

    async def _next(_r: Request) -> Response:
        return Response(body=b"ok")

    resp = await mw.handle(req, _next)
    assert "access-control-allow-origin" not in resp.headers


# ---------------------------------------------------------------------------
# M2: CookieSessionStore fails closed on missing / invalid 'e' claim
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        '{"id":"' + "a" * 40 + '","d":{"k":"v"}}',
        '{"id":"' + "a" * 40 + '","d":{"k":"v"},"e":true}',
        '{"id":"' + "a" * 40 + '","d":{"k":"v"},"e":"never"}',
        '{"id":"' + "a" * 40 + '","d":{"k":"v"},"e":null}',
    ],
)
def test_cookie_session_store_rejects_missing_or_invalid_expiry(payload: str) -> None:
    enc = Encrypter(generate_key())
    store = CookieSessionStore(enc, cookie_name="karu_session")
    assert store.decode_cookie(payload, already_decrypted=True) is None


# ---------------------------------------------------------------------------
# M4: OTelTracer.scrubbed_provider() scrubs attributes, names, and exceptions
# ---------------------------------------------------------------------------


def test_otel_scrubbed_provider_redacts_secrets_and_exceptions() -> None:
    recorded: dict[str, Any] = {"name": "", "attrs": {}, "events": [], "status": None}

    class _FakeSpan:
        def is_recording(self) -> bool:
            return True

        def set_attribute(self, key: str, value: Any) -> None:
            recorded["attrs"][key] = value

        def set_attributes(self, attrs: dict[str, Any]) -> None:
            recorded["attrs"].update(attrs)

        def add_event(self, name: str, attributes: dict[str, Any] | None = None, **_: Any) -> None:
            recorded["events"].append((name, attributes))

        def set_status(self, status: Any, description: str | None = None) -> None:
            recorded["status"] = (status, description)

    class _FakeTracer:
        @contextlib.contextmanager
        def start_as_current_span(
            self, name: str, attributes: dict[str, Any] | None = None, **_: Any
        ) -> Any:
            recorded["name"] = name
            if attributes:
                recorded["attrs"].update(attributes)
            yield _FakeSpan()

    class _FakeProvider:
        def get_tracer(self, *_: Any, **__: Any) -> _FakeTracer:
            return _FakeTracer()

    tracer = OTelTracer(provider=_FakeProvider(), secret_keys=("custom_secret",))
    wrapped_provider = tracer.scrubbed_provider()
    wrapped_tracer = wrapped_provider.get_tracer("pydantic_ai")

    class _FakeStatus:
        def __init__(self, status_code: str, description: str) -> None:
            self.status_code = status_code
            self.description = description

    with (
        pytest.raises(RuntimeError),
        wrapped_tracer.start_as_current_span(
            "call Bearer super-secret-tok",
            attributes={"custom_secret": "raw-val", "ok": "hello"},
        ) as span,
    ):
        span.set_attribute("api_key", "sk-123456")
        span.set_status(_FakeStatus("ERROR", "Authorization: Bearer status-secret-42"))
        assert recorded["status"] is not None
        assert "status-secret-42" not in (recorded["status"][1] or "")
        raise RuntimeError("failed with Authorization: Bearer top-secret-999")

    assert "super-secret-tok" not in recorded["name"]
    assert recorded["attrs"]["custom_secret"] == "[REDACTED]"
    assert recorded["attrs"]["api_key"] == "[REDACTED]"
    assert recorded["attrs"]["ok"] == "hello"
    assert recorded["events"]
    exc_attrs = recorded["events"][0][1]
    assert "top-secret-999" not in exc_attrs["exception.message"]
    assert "top-secret-999" not in exc_attrs["exception.stacktrace"]


# ---------------------------------------------------------------------------
# L6: Client.public_only() does not leak traceparent header
# ---------------------------------------------------------------------------


async def test_public_only_http_client_omits_traceparent() -> None:
    captured: list[dict[str, str]] = []

    async def route(_req: Request) -> Response:
        async with Client()._traced_call("GET", "https://example.com/normal", {}) as (call, _):
            captured.append(dict(call["kwargs"].get("headers") or {}))
        async with (
            Client().public_only()._traced_call("GET", "https://example.com/public", {}) as (
                call,
                _,
            )
        ):
            captured.append(dict(call["kwargs"].get("headers") or {}))
        return Response(body=b"ok")

    app = App(
        Options(
            env=read_testing_env(),
            routes=Routes(web=lambda r: r.get("/test", route)),
        )
    )
    tp = f"00-{'0' * 31}1-{'0' * 15}1-01"
    async with TestClient(app) as client:
        (await client.get("/test", headers={"traceparent": tp})).assert_ok()

    assert "traceparent" in {k.lower() for k in captured[0]}
    assert "traceparent" not in {k.lower() for k in captured[1]}


# ---------------------------------------------------------------------------
# L11: karu_push cookie is HMAC-authenticated independently of EncryptCookies
# ---------------------------------------------------------------------------


def test_push_device_cookie_requires_valid_hmac() -> None:
    app = App(Options(env=read_testing_env({"APP_KEY": generate_key()})))
    dev = PushDevice(id="dev-123", user_key="user-456")
    cookie = device_cookie(app, dev)

    def _req(raw_cookie: str) -> Request:
        raw_headers = [(b"cookie", f"{COOKIE_NAME}={raw_cookie}".encode())]
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/",
            "query_string": b"",
            "headers": raw_headers,
        }
        return Request(
            scope,
            BoundedReceive(_empty_receive, max_bytes=1024),
            app=app,
            headers=Headers(raw=raw_headers),
            ip="127.0.0.1",
            is_secure=True,
            host="app.example.com",
        )

    assert read_device(_req(cookie.value)) == dev
    assert read_device(_req("dev-123.user-456.nonce-without-sig")) is None
    assert read_device(_req(f"{cookie.value[:-4]}dead")) is None


# ---------------------------------------------------------------------------
# I2: pydantic.SecretStr is also refused by Karu JSON serializer
# ---------------------------------------------------------------------------


def test_pydantic_secret_str_refused_in_json() -> None:
    with pytest.raises(TypeError, match="Refusing to serialize secret"):
        karu_json_dumps({"token": pydantic.SecretStr("top-secret")})


def test_scrubbed_provider_attaches_wrapped_span_and_works_with_use_span() -> None:
    import asyncio

    otel_trace = pytest.importorskip("opentelemetry.trace")
    sdk_trace = pytest.importorskip("opentelemetry.sdk.trace")
    sdk_export = pytest.importorskip("opentelemetry.sdk.trace.export")
    in_mem = pytest.importorskip("opentelemetry.sdk.trace.export.in_memory_span_exporter")

    exporter = in_mem.InMemorySpanExporter()
    raw_provider = sdk_trace.TracerProvider()
    raw_provider.add_span_processor(sdk_export.SimpleSpanProcessor(exporter))
    tracer = OTelTracer(provider=raw_provider, secret_keys=("api_key",))
    scrubbed_tracer = tracer.scrubbed_provider().get_tracer("pydantic_ai")

    # 1. get_current_span() inside start_as_current_span() must return the scrubbing wrapper
    with scrubbed_tracer.start_as_current_span("agent.run"):
        current = otel_trace.get_current_span()
        current.set_attribute("api_key", "super-secret-value")
        current.set_attribute("safe", "visible")
        current.record_exception(RuntimeError("api_key=leak-via-current-span"))

    # 2. opentelemetry.trace.use_span(start_span(...)) must recognize _ScrubbingSpan as a Span
    manual_span = scrubbed_tracer.start_span("agent.durable")
    assert isinstance(manual_span, otel_trace.Span)
    with pytest.raises(RuntimeError), otel_trace.use_span(manual_span, end_on_exit=True):
        raise RuntimeError("api_key=leak-via-use-span")

    # 3. CancelledError (BaseException, not Exception) must not record an error status/event
    with (
        pytest.raises(asyncio.CancelledError),
        scrubbed_tracer.start_as_current_span("agent.cancel"),
    ):
        raise asyncio.CancelledError

    spans = exporter.get_finished_spans()
    assert len(spans) == 3

    current_span_rec, durable_span_rec, cancel_span_rec = spans
    assert current_span_rec.attributes is not None
    assert current_span_rec.attributes["api_key"] == "[REDACTED]"
    assert current_span_rec.attributes["safe"] == "visible"
    assert current_span_rec.events
    assert "leak-via-current-span" not in str(current_span_rec.events[0].attributes)

    assert durable_span_rec.events
    assert "leak-via-use-span" not in str(durable_span_rec.events[0].attributes)
    assert "leak-via-use-span" not in (durable_span_rec.status.description or "")

    assert not cancel_span_rec.events
    assert cancel_span_rec.status.status_code != otel_trace.StatusCode.ERROR
