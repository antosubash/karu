"""Regression and boundary tests for Stage A round 1 pass 2 findings."""

from __future__ import annotations

import email.message
import http.cookiejar
from collections.abc import MutableMapping
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from urllib.request import Request as UrlRequest

import httpx2
import pytest

from karu import App, Options, Routes, process
from karu.cache.stores_local import MemoryStore
from karu.config.env import Env
from karu.middleware.security import TrustHosts
from karu.process.pipeline import PipeStep
from karu.rate import RateLimiter, Throttle
from karu.reverb import ChannelHub
from karu.routing import Router
from karu.storage import MemoryDisk, disk_file
from karu.storage.contracts import StorageError
from karu.storage.s3 import S3Config, S3Disk
from karu.testing import TestClient
from karu.testing._cookies import ScopedCookieJar, parse_cookie_expiry_updates
from karu.web import Request, Response, WebSocket, text
from karu.web import json_response as json_resp
from karu.web._file_ranges import parse_byte_ranges


async def _run_ws(
    app: App,
    path: str,
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []
    queue = iter([{"type": "websocket.connect"}])

    async def receive() -> MutableMapping[str, Any]:
        return next(queue, {"type": "websocket.disconnect", "code": 1000})

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(dict(message))

    scope: dict[str, Any] = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": headers or [(b"host", b"example.com")],
        "client": ("203.0.113.10", 50000),
    }
    await app(scope, receive, send)
    return sent


async def test_websocket_internal_timeout_reporting_and_trust_hosts_layers() -> None:
    reported: list[BaseException] = []

    class _Reporter:
        async def report(self, exc: BaseException, **context: Any) -> None:
            reported.append(exc)

    async def ws_internal_timeout(ws: WebSocket) -> None:
        await ws.accept()
        raise TimeoutError("db timed out")

    async def ws_ok(ws: WebSocket) -> None:
        await ws.accept()
        await ws.close()

    def web_routes(r: Router) -> None:
        r.websocket("/inner-timeout", ws_internal_timeout)
        r.timeout(2.0).websocket("/inner-timeout-long", ws_internal_timeout)
        r.timeout(0).websocket("/zero-timeout", ws_ok)
        r.middleware(TrustHosts(["route.example"], env="production")).websocket(
            "/route-guard", ws_ok
        )
        r.stack("api").websocket("/stack-guard", ws_ok)
        r.stack("api").without(TrustHosts).websocket("/stack-bypass", ws_ok)

    app = App(
        Options(
            routes=Routes(web=web_routes),
            env=Env({"APP_URL": "https://example.com", "TRUSTED_PROXIES": ""}),
            middleware=lambda stacks: (
                stacks.global_.replace(TrustHosts, TrustHosts(["example.com"], env="production")),
                stacks.api.append(TrustHosts(["api.example"], env="production")),
            ),
        )
    )
    app_any: Any = app
    app_any.error_reporter = _Reporter()

    # Global TrustHosts blocks unmatched paths before route matching (1008)
    assert await _run_ws(app, "/missing", headers=[(b"host", b"evil.example")]) == [
        {"type": "websocket.close", "code": 1008}
    ]
    # Handler-internal TimeoutError reports and closes 1011 (not 1001)
    r1 = await _run_ws(app, "/inner-timeout")
    assert r1[-1] == {"type": "websocket.close", "code": 1011}
    r2 = await _run_ws(app, "/inner-timeout-long")
    assert r2[-1] == {"type": "websocket.close", "code": 1011}
    assert len(reported) == 2

    # route.timeout == 0 bypasses wait_for cleanly
    r_zero = await _run_ws(app, "/zero-timeout")
    assert any(m.get("type") == "websocket.accept" for m in r_zero)

    # Route-level and stack-level TrustHosts guards (and without())
    assert await _run_ws(app, "/route-guard", headers=[(b"host", b"example.com")]) == [
        {"type": "websocket.close", "code": 1008}
    ]
    assert await _run_ws(app, "/stack-guard", headers=[(b"host", b"example.com")]) == [
        {"type": "websocket.close", "code": 1008}
    ]
    r_bypass = await _run_ws(app, "/stack-bypass", headers=[(b"host", b"example.com")])
    assert any(m.get("type") == "websocket.accept" for m in r_bypass)


async def test_s3_416_matching_media_type_validation_and_max_ranges() -> None:
    import obstore
    from obstore.store import MemoryStore as ObMemoryStore

    s3_mem = S3Disk(S3Config(bucket="test"))
    s3_mem._store = ObMemoryStore()
    await s3_mem.put("data.bin", b"0123456789")

    with (
        patch.object(
            obstore,
            "get_range_async",
            side_effect=obstore.exceptions.GenericError("timeout after 416ms"),
        ),
        pytest.raises(StorageError),
    ):
        await s3_mem.get_range("data.bin", 10, 15)

    with patch.object(
        obstore,
        "get_range_async",
        side_effect=obstore.exceptions.GenericError("HTTP status: 416 Range Not Satisfiable"),
    ):
        assert await s3_mem.get_range("data.bin", 10, 15) == b""

    mem = MemoryDisk()
    await mem.put("file.txt", b"0123456789abcdef", content_type="text/plain")

    def routes(r: Router) -> None:
        r.get(
            "/badct",
            lambda req: disk_file(mem, "file.txt", content_type="text/plain\r\nX: 1", request=req),
        )

    app = App(Options(routes=Routes(web=routes)))
    async with TestClient(app) as client:
        (await client.get("/badct")).assert_status(500)
        (await client.get("/badct", headers={"Range": "bytes=0-3"})).assert_status(500)
        (await client.get("/badct", headers={"Range": "bytes=0-1, 4-5"})).assert_status(500)

    ranges_100 = ",".join(f"{i}-{i}" for i in range(0, 200, 2))
    ranges_101 = ",".join(f"{i}-{i}" for i in range(0, 202, 2))
    parsed_100, status_100 = parse_byte_ranges(f"bytes={ranges_100}", 500)
    parsed_101, status_101 = parse_byte_ranges(f"bytes={ranges_101}", 500)
    assert status_100 == 0 and parsed_100 is not None and len(parsed_100) == 100
    assert status_101 == 0 and parsed_101 == []


async def test_rate_limiter_zero_unnamed_and_check_consistency() -> None:
    limiter = RateLimiter(MemoryStore())
    q0 = await limiter.check("k", 0, 60.0)
    qn = await limiter.check("k", -1, 60.0)
    assert (q0.allowed, q0.remaining, q0.retry_after, q0.limit) == (False, 0, 60.0, 0)
    assert (qn.allowed, qn.remaining, qn.retry_after, qn.limit) == (False, 0, 60.0, 0)

    def routes(r: Router) -> None:
        async def _ok(_req: Request) -> Response:
            return text("ok")

        r.get("/deny", _ok).middleware(Throttle(0, 60, limiter=limiter))

    app = App(Options(routes=Routes(web=routes)))
    async with TestClient(app) as client:
        res = await client.get("/deny")
        res.assert_status(429)


async def test_cache_store_factory_keyword_only_signatures() -> None:
    f1: Any = lambda *, debug=False: {"default": MemoryStore()}  # noqa: E731
    f2: Any = lambda prefix="x", *, app: {"default": MemoryStore()}  # noqa: E731
    f3: Any = lambda *args, app: {"default": MemoryStore()}  # noqa: E731
    for factory in (f1, f2, f3):
        app = App(Options(cache_stores=factory))
        await app.cache.put("k", "v", ttl=60)
        assert await app.cache.get("k") == "v"


async def test_reverb_authorizer_signatures_and_id_collision_ownership() -> None:
    hub = ChannelHub()
    hub.authorize("varpos.{team}", lambda ws, *args, team: team == "core")
    hub.authorize("kw1.{team}", lambda *, team: team == "core")
    hub.authorize("kw2.{room}.{user}", lambda *, room, user: room == "r1" and user == "u1")
    hub.authorize("self.{ws}", lambda ws, **kw: ws == "tok" and not kw)

    expected_ws = object()
    hub.authorize("posonly_ws.{ws}", lambda ws, /, **kw: ws is expected_ws and kw == {"ws": "tok"})
    hub.authorize("varpos_varkw.{ws}", lambda ws, *args, **kw: ws == "tok" and not args and not kw)
    hub.authorize("posonly_and_kwonly.{a}.{b}", lambda ws, x, /, *, b: x == "aval" and b == "bval")
    hub.authorize(
        "varpos_kwonly.{team}.{user}", lambda ws, *args, team: args == ("u1",) and team == "core"
    )
    hub.authorize(
        "varpos_mixed.{b}.{a}", lambda ws, a, *args, b: a == "aval" and args == () and b == "bval"
    )

    assert await hub.can_subscribe("varpos.core", object()) is True
    assert await hub.can_subscribe("varpos.nope", object()) is False
    assert await hub.can_subscribe("kw1.core", object()) is True
    assert await hub.can_subscribe("kw2.r1.u1", object()) is True
    assert await hub.can_subscribe("kw2.r1.u2", object()) is False
    assert await hub.can_subscribe("self.tok", object()) is True
    assert await hub.can_subscribe("posonly_ws.tok", expected_ws) is True
    assert await hub.can_subscribe("varpos_varkw.tok", expected_ws) is True
    assert await hub.can_subscribe("posonly_and_kwonly.aval.bval", expected_ws) is True
    assert await hub.can_subscribe("varpos_kwonly.core.u1", expected_ws) is True
    hub.authorize(
        "varpos_posonly_order.{x}.{a}.{b}",
        lambda ws, x, /, a, *args, b: x == "X" and a == "A" and args == () and b == "B",
    )
    assert await hub.can_subscribe("varpos_mixed.bval.aval", expected_ws) is True
    assert await hub.can_subscribe("varpos_posonly_order.X.A.B", expected_ws) is True

    ws_old = object()
    ws_new = object()
    hub.subscribe("room.a", ws_old)
    # Simulate id() collision by looking up ws_new under ws_old's id key
    with patch("karu.reverb.hub.id", return_value=id(ws_old)):
        hub.unsubscribe("room.a", ws_new)
        assert hub.connection_count() == 1
        assert hub.connection_count("room.a") == 1
        hub.disconnect(ws_new)
        assert hub.connection_count() == 1
        assert hub.connection_count("room.a") == 1


async def test_process_memoryview_and_duplicate_pipestep_sequence() -> None:
    mv: Any = memoryview(b"echo")
    for call in (
        lambda: process.pipe(lambda p: p.command(mv)),
        lambda: process.pool(lambda p: p.command(mv)),
        lambda: process.pipe([mv]),
        lambda: process.pool([mv]),
    ):
        with pytest.raises(TypeError):
            await call()

    with pytest.raises(ValueError, match="Duplicate pool key"):
        await process.pool(
            [
                PipeStep(command="exit 1", is_shell=True, name="dup"),
                PipeStep(command="exit 0", is_shell=True, name="dup"),
            ]
        )


async def test_post_json_header_preservation_and_cookie_edge_cases() -> None:
    async def echo(request: Request) -> Response:
        return json_resp(
            {
                "tags": request.headers.getlist("x-tag"),
                "ctypes": request.headers.getlist("content-type"),
                "body": await request.json(),
            }
        )

    def routes(r: Router) -> None:
        r.post("/echo", echo)

    app = App(Options(routes=Routes(web=routes)))
    async with TestClient(app) as client:
        r1 = await client.post_json("/echo", None, headers=[("X-Tag", "1"), ("X-Tag", "2")])
        assert r1.json()["tags"] == ["1", "2"]
        r2 = await client.post_json(
            "/echo", None, headers=[(b"content-type", b"application/merge-patch+json")]
        )
        assert r2.json()["ctypes"] == ["application/merge-patch+json"]

    now = datetime(2026, 1, 1, tzinfo=UTC)
    updates = parse_cookie_expiry_updates(
        "a=1; Max-Age=60; Secure; Partitioned; Path=/",
        now,
        httpx2.URL("https://app.example/"),
    )
    assert len(updates) == 1
    assert updates[0][1] == now + timedelta(seconds=60)

    jar = ScopedCookieJar(policy=http.cookiejar.DefaultCookiePolicy(rfc2965=True))
    msg = email.message.Message()
    msg["Set-Cookie2"] = "bad=1; Domain=evil.example; Version=1; Path=/"
    msg["Set-Cookie2"] = r'esc="a\"; domain=evil.example"; Version=1; Path=/'

    class _Resp:
        def info(self) -> email.message.Message:
            return msg

    jar.extract_cookies(_Resp(), UrlRequest("https://app.example/"))
    assert {c.name for c in jar} == {"esc"}
