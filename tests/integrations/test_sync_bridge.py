"""Regression tests for Round-3 DX issues from karu-sync-bridge (SYNC-001..005, 007..010).

Note: SYNC-006 (HttpFake.assert_sent callable matching TransportError entries with
response=None) is intentionally left unchanged because GW-002 in
tests/http/test_webhook_gateway.py explicitly locks skipping response=None entries.
"""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx2
import pytest
from rich.console import Console as RichConsole

from karu import App, Options, Routes, httpclient, log
from karu.config.env import Env, read_testing_env
from karu.config.models import LogConfig
from karu.console import parse_params
from karu.console.builtin import RouteListCommand
from karu.console.command import ConsoleContext
from karu.event.commands import EventListCommand
from karu.httpclient import Client, HttpConnectionError
from karu.log.scrubber import (
    REDACTED,
    SECRET_KEYS,
    is_secret_key,
    make_scrub_processor,
    scrub_value,
)
from karu.middleware.base import MiddlewareStacks, Next
from karu.package import Registrar
from karu.routing import Router
from karu.testing import HttpFake, TestClient
from karu.web import SECRET_HEADERS, Request, Response, scrub_headers
from karu.web.response import json_response


def _console_ctx(
    app: Any, args: tuple[str, ...] = (), *, command: Any
) -> tuple[ConsoleContext, io.StringIO]:
    buf = io.StringIO()
    ctx = ConsoleContext(
        app=app,
        params=parse_params(command, args),
        console=RichConsole(file=buf, width=120, force_terminal=False, no_color=True),
    )
    return ctx, buf


class _TrackingStream(httpx2.AsyncByteStream):
    def __init__(self, chunks: list[bytes], label: str, closed: list[str]) -> None:
        self._chunks = chunks
        self._label = label
        self._closed = closed

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk

    async def aclose(self) -> None:
        self._closed.append(self._label)


# ---------------------------------------------------------------------------
# SYNC-001: SECRET_KEYS and SECRET_HEADERS include X-API-Key / X-Auth-Token
# ---------------------------------------------------------------------------


def test_scrubber_and_web_headers_redact_api_key_and_auth_token() -> None:
    assert "x_api_key" in SECRET_KEYS
    assert "x_auth_token" in SECRET_KEYS
    assert "x-auth-token" in SECRET_HEADERS
    assert is_secret_key("X-API-Key")
    assert is_secret_key("x-api-key")
    assert is_secret_key("X-Auth-Token")
    assert is_secret_key("x_auth_token")

    scrubbed = scrub_value({"X-API-Key": "key-123", "X-Auth-Token": "tok-123", "ok": "yes"})
    assert scrubbed == {"X-API-Key": REDACTED, "X-Auth-Token": REDACTED, "ok": "yes"}

    headers = dict(scrub_headers({"X-API-Key": "k-raw", "X-Auth-Token": "tok-raw", "Host": "a"}))
    assert headers == {"X-API-Key": REDACTED, "X-Auth-Token": REDACTED, "Host": "a"}

    stream = io.StringIO()
    app_logger = log.create_logger(
        LogConfig(channel="stderr", format="json", level="INFO"),
        stream=stream,
    )
    app_logger.info(
        "inbound",
        headers={"x-api-key": "k-raw", "x-auth-token": "tok-raw", "x-ok": "visible"},
    )
    record = json.loads(stream.getvalue().strip())
    assert record["headers"]["x-api-key"] == REDACTED
    assert record["headers"]["x-auth-token"] == REDACTED
    assert record["headers"]["x-ok"] == "visible"


# ---------------------------------------------------------------------------
# SYNC-002: Inline secret redaction & Options log_secret_keys / processors
# ---------------------------------------------------------------------------


async def test_inline_redaction_and_options_log_hooks_without_global_state() -> None:
    assert scrub_value("saw header Bearer raw-secret") == f"saw header Bearer {REDACTED}"
    assert scrub_value("saw header Basic dXNlcjpwYXNz==") == f"saw header Basic {REDACTED}"
    assert scrub_value("saw header Basic raw-secret") == f"saw header Basic {REDACTED}"
    assert scrub_value("Using Basic Auth") == "Using Basic Auth"
    assert scrub_value("Return a basic JSON health payload") == "Return a basic JSON health payload"
    assert (
        scrub_value("https://example.test/cb?token=leak123&ok=1")
        == f"https://example.test/cb?token={REDACTED}&ok=1"
    )
    assert (
        scrub_value(
            "https://example.test/cb?api_key=k1&access_token=t1&secret=s1&new_password=p1#frag"
        )
        == f"https://example.test/cb?api_key={REDACTED}&access_token={REDACTED}"
        f"&secret={REDACTED}&new_password={REDACTED}#frag"
    )
    assert (
        scrub_value("https://example.test/cb?my_token=t1&token_count=3")
        == f"https://example.test/cb?my_token={REDACTED}&token_count=3"
    )
    assert scrub_value(
        {"custom-ssn": "111-22-3333", "url": "https://x.test?custom_ssn=111-22-3333"},
        extra_secret_keys=("custom_ssn",),
    ) == {"custom-ssn": REDACTED, "url": f"https://x.test?custom_ssn={REDACTED}"}

    # Verify make_scrub_processor does not leak extra keys across loggers.
    proc_with = make_scrub_processor(("custom_ssn",))
    ev_with: dict[str, Any] = {"custom_ssn": "111-22-3333"}
    assert proc_with(None, "info", ev_with)["custom_ssn"] == REDACTED
    proc_default = make_scrub_processor()
    ev_default: dict[str, Any] = {"custom_ssn": "111-22-3333"}
    assert proc_default(None, "info", ev_default)["custom_ssn"] == "111-22-3333"

    def _tag_processor(_logger: Any, _method: str, event_dict: Any) -> Any:
        event_dict["redactor_hook"] = "ran"
        return event_dict

    env = Env(
        read_testing_env(
            {"LOG_FORMAT": "json", "LOG_LEVEL": "INFO", "LOG_CHANNEL": "stderr"}
        ).as_dict()
    )
    # App A has custom log_secret_keys + log_extra_processors; App B does not.
    app_a = App(
        Options(
            env=env,
            log_secret_keys=("custom_ssn",),
            log_extra_processors=(_tag_processor,),
        )
    )
    app_b = App(Options(env=env))

    buf_a = io.StringIO()
    buf_b = io.StringIO()
    # Swap sink stream only via create_logger to verify Options wiring matches env format/level.
    assert any(p is _tag_processor for p in app_a.logger._processors)
    assert all(p is not _tag_processor for p in app_b.logger._processors)

    logger_a = log.create_logger(
        app_a.config.log,
        env=app_a.config.app.env,
        stream=buf_a,
        extra_secret_keys=app_a.options.log_secret_keys,
        extra_processors=app_a.options.log_extra_processors,
    )
    logger_b = log.create_logger(
        app_b.config.log,
        env=app_b.config.app.env,
        stream=buf_b,
        extra_secret_keys=app_b.options.log_secret_keys,
        extra_processors=app_b.options.log_extra_processors,
    )
    logger_a.info(
        "sync",
        custom_ssn="111-22-3333",
        note="saw header Bearer raw-secret",
        url="https://example.test/cb?token=leak123",
    )
    logger_b.info("sync", custom_ssn="111-22-3333")

    rec_a = json.loads(buf_a.getvalue().strip())
    assert rec_a["custom_ssn"] == REDACTED
    assert rec_a["note"] == f"saw header Bearer {REDACTED}"
    assert rec_a["url"] == f"https://example.test/cb?token={REDACTED}"
    assert rec_a["redactor_hook"] == "ran"

    rec_b = json.loads(buf_b.getvalue().strip())
    assert rec_b["custom_ssn"] == "111-22-3333"
    assert "redactor_hook" not in rec_b


# ---------------------------------------------------------------------------
# SYNC-003: as_multipart() without attach() still sends multipart/form-data
# ---------------------------------------------------------------------------


async def test_as_multipart_without_attach_emits_multipart_form_data() -> None:
    with HttpFake() as fake:
        fake.fake("https://sync.test/*", HttpFake.response(json={"ok": True}))
        resp = await (
            httpclient.base_url("https://sync.test")
            .as_multipart()
            .post_json("/form", data={"mode": "delta", "tag": ["a", "b"]})
        )
        assert resp == {"ok": True}
        req, _ = fake.recorded()[0]
        assert req.headers["content-type"].startswith("multipart/form-data;")
        assert b'name="mode"' in req.content
        assert b"delta" in req.content
        assert req.content.count(b'name="tag"') == 2
        assert b"a" in req.content and b"b" in req.content


# ---------------------------------------------------------------------------
# SYNC-004: Client.stream() honors retry() and closes failed attempt streams
# ---------------------------------------------------------------------------


async def test_stream_retries_on_503_and_transport_error_and_closes_attempts() -> None:
    closed: list[str] = []
    attempts = 0

    def _handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        assert request.headers.get("authorization", "").startswith("Basic ")
        if attempts == 1:
            raise httpx2.ConnectError("transient", request=request)
        if attempts == 2:
            return httpx2.Response(503, stream=_TrackingStream([b"retry"], "attempt-2", closed))
        return httpx2.Response(
            200, stream=_TrackingStream([b"ok-", b"stream"], "attempt-3", closed)
        )

    async with (
        Client()
        .with_transport(httpx2.MockTransport(_handler))
        .with_basic_auth("user", "pass")
        .retry(2, backoff=0.001) as client
    ):
        collected: list[bytes] = []
        async with client.stream("GET", "https://stream.test/flaky") as resp:
            assert resp.status == 200
            async for chunk in resp.aiter_bytes():
                collected.append(chunk)

    assert attempts == 3
    assert collected == [b"ok-", b"stream"]
    assert closed == ["attempt-2", "attempt-3"]


# ---------------------------------------------------------------------------
# SYNC-005: HttpConnectionError message fallback on empty TransportError
# ---------------------------------------------------------------------------


async def test_transport_error_without_message_formats_type_method_and_url() -> None:
    def _timeout(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("", request=request)

    async with Client().with_transport(httpx2.MockTransport(_timeout)) as client:
        with pytest.raises(HttpConnectionError) as send_exc:
            await client.get("https://slow.test/api?delay=0.5")
        assert str(send_exc.value) == "ReadTimeout (GET https://slow.test/api?delay=0.5)"

        with pytest.raises(HttpConnectionError) as stream_exc:
            async with client.stream("GET", "https://slow.test/stream"):
                pass
        assert str(stream_exc.value) == "ReadTimeout (GET https://slow.test/stream)"


# ---------------------------------------------------------------------------
# SYNC-007: route:list --json and table reflect stack and global middleware
# ---------------------------------------------------------------------------


async def test_route_list_includes_stack_and_global_middleware_counts() -> None:
    async def mw_a(request: Request, nxt: Next) -> Response:
        return await nxt(request)

    async def mw_b(request: Request, nxt: Next) -> Response:
        return await nxt(request)

    def _middleware(stacks: MiddlewareStacks) -> None:
        stacks.api.append(mw_a, mw_b)

    def _api(router: Router) -> None:
        async def sync_status(_r: Request) -> Response:
            return json_response({"ok": True})

        router.get("/sync", sync_status).name("api.sync")
        router.get("/public", sync_status).without(mw_a).name("api.public")
        router.get("/custom", sync_status).middleware(mw_a).name("api.custom")

    opts = Options(routes=Routes(api=_api, health="/up"), middleware=_middleware)
    async with TestClient(opts) as client:
        expected_global = len(client.app._middleware.global_)
        ctx, buf = _console_ctx(client.app, ("--json",), command=RouteListCommand())
        assert await RouteListCommand().handle(ctx) == 0
        rows = {row["name"]: row for row in json.loads(buf.getvalue())}

        assert rows["api.sync"]["middleware_count"] == 2
        assert rows["api.sync"]["stack_middleware_count"] == 2
        assert rows["api.sync"]["global_middleware_count"] == expected_global

        assert rows["api.public"]["middleware_count"] == 1
        assert rows["api.public"]["stack_middleware_count"] == 1
        assert rows["api.public"]["global_middleware_count"] == expected_global

        assert rows["api.custom"]["middleware_count"] == 3
        assert rows["api.custom"]["stack_middleware_count"] == 2
        assert rows["api.custom"]["global_middleware_count"] == expected_global

        assert rows["health"]["middleware_count"] == 0
        assert rows["health"]["stack_middleware_count"] == 0
        assert rows["health"]["global_middleware_count"] == 0


# ---------------------------------------------------------------------------
# SYNC-008: Client.delete_json() returns None on 204 / empty body
# ---------------------------------------------------------------------------


async def test_delete_json_handles_204_and_empty_body() -> None:
    with HttpFake() as fake:
        fake.fake("https://api.test/empty204", HttpFake.response(b"", status=204))
        fake.fake("https://api.test/empty200", HttpFake.response(b"   ", status=200))
        fake.fake("https://api.test/json", HttpFake.response(json={"deleted": True}, status=200))

        assert await httpclient.delete_json("https://api.test/empty204") is None
        assert await httpclient.delete_json("https://api.test/empty200") is None
        assert await httpclient.delete_json("https://api.test/json") == {"deleted": True}


# ---------------------------------------------------------------------------
# SYNC-009: Client supports async with (__aenter__ / __aexit__)
# ---------------------------------------------------------------------------


async def test_client_async_context_manager_closes_pooled_clients() -> None:
    transport = httpx2.MockTransport(lambda _req: httpx2.Response(200, json={"ok": True}))
    async with Client().with_transport(transport) as client:
        resp = await client.get_json("https://cm.test/ping")
        assert resp == {"ok": True}
        pooled = list(client._pool._clients)
        assert len(pooled) == 1
        assert not pooled[0].is_closed

    assert pooled[0].is_closed
    assert client._client is None
    # Extra close after __aexit__ remains a safe no-op.
    await asyncio.sleep(0)
    await client.close()


# ---------------------------------------------------------------------------
# SYNC-010: Registrar.listen(..., name=...) forwards listener label
# ---------------------------------------------------------------------------


async def test_registrar_listen_accepts_name_for_event_list() -> None:
    @dataclass(frozen=True, slots=True)
    class SyncCompleted:
        count: int

    class _SyncMetricsPackage:
        def register(self, r: Registrar) -> None:
            def _closure(_ev: SyncCompleted) -> None:
                return None

            r.listen(SyncCompleted, _closure, name="sync.metrics_recorder")
            r.listen(SyncCompleted, _closure, after_commit=True, name="sync.metrics_after_commit")
            r.listen(SyncCompleted, _closure)

    async with TestClient(Options(packages=(_SyncMetricsPackage(),))) as client:
        ctx, buf = _console_ctx(client.app, ("--json",), command=EventListCommand())
        assert await EventListCommand().handle(ctx) == 0
        items = json.loads(buf.getvalue())
        assert [item["listener"] for item in items[:2]] == [
            "sync.metrics_recorder",
            "sync.metrics_after_commit",
        ]
        assert items[0]["after_commit"] is False
        assert items[1]["after_commit"] is True
        assert items[2]["listener"]
