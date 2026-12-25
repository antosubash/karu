"""Regression tests for Stage A round 1 correctness and maintainability fixes."""

from __future__ import annotations

import asyncio
import builtins
import email.message
import http.cookiejar
import time
from collections.abc import AsyncIterator, MutableMapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.request import Request as UrlRequest

import httpx2
import pytest
from pydantic import ValidationError as PydanticValidationError

from karu import App, Options, Routes, process
from karu.cache.stores_local import MemoryStore
from karu.config.env import Env
from karu.middleware.security import TrustHosts
from karu.package import Registrar
from karu.rate import Limit, RateLimiter, Throttle
from karu.reverb import ChannelHub
from karu.routing import Router
from karu.storage import LocalDisk, MemoryDisk, disk_file
from karu.storage.contracts import Metadata, SignedRequest
from karu.storage.s3 import S3Config, S3Disk
from karu.testing import StorageFake, TestClient
from karu.testing._cookies import ScopedCookieJar, parse_cookie_expiry_updates
from karu.testing.contracts.storage import contract_disk_operations
from karu.web import Request, Response, WebSocket, text
from karu.web import json_response as json_resp


async def _run_ws(
    app: App,
    path: str,
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
    client: tuple[str, int] = ("203.0.113.10", 50000),
    scheme: str = "ws",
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
        "scheme": scheme,
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": headers or [(b"host", b"example.com")],
        "client": client,
    }
    await app(scope, receive, send)
    return sent


async def test_websocket_enforces_trust_hosts_timeout_and_strips_forwarded_headers() -> None:
    seen_headers: dict[str, str] = {}

    async def ws_echo_headers(ws: WebSocket) -> None:
        await ws.accept()
        seen_headers.update(dict(ws.headers))
        await ws.close()

    async def ws_slow(ws: WebSocket) -> None:
        await ws.accept()
        await asyncio.sleep(5.0)

    def web_routes(r: Router) -> None:
        r.websocket("/headers", ws_echo_headers)
        r.timeout(0.05).websocket("/slow", ws_slow)

    app = App(
        Options(
            routes=Routes(web=web_routes),
            env=Env({"APP_URL": "https://example.com", "TRUSTED_PROXIES": ""}),
            middleware=lambda stacks: stacks.global_.replace(
                TrustHosts, TrustHosts(["example.com"], env="production")
            ),
        )
    )
    blocked = await _run_ws(app, "/headers", headers=[(b"host", b"evil.example")])
    assert blocked == [{"type": "websocket.close", "code": 1008}]

    allowed = await _run_ws(
        app,
        "/headers",
        headers=[
            (b"host", b"example.com"),
            (b"x-forwarded-for", b"198.51.100.9"),
            (b"x-forwarded-host", b"spoof.example"),
            (b"forwarded", b"for=198.51.100.9"),
        ],
        client=("203.0.113.10", 50000),
    )
    assert any(msg.get("type") == "websocket.accept" for msg in allowed)
    assert "x-forwarded-for" not in seen_headers
    assert "x-forwarded-host" not in seen_headers
    assert "forwarded" not in seen_headers

    timed_out = await _run_ws(app, "/slow", headers=[(b"host", b"example.com")])
    assert timed_out[-1] == {"type": "websocket.close", "code": 1001}


class _ShrinkingDisk:
    """Fake Disk reporting size=16 on stat() but returning only 8 bytes then b''."""

    def __init__(self, *, etag: str | None = '"v1"') -> None:
        self._etag = etag
        self._modified = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    async def stat(self, path: str) -> Metadata:
        return Metadata(
            path=path,
            size=16,
            last_modified=self._modified,
            content_type="application/octet-stream",
            etag=self._etag,
        )

    async def get(self, path: str) -> bytes:
        return b"01234567"

    async def get_range(self, path: str, start: int, end: int) -> bytes:
        return b"01234567"[start:end]

    async def get_stream(
        self, path: str, *, start: int = 0, end: int | None = None, chunk_size: int = 65536
    ) -> AsyncIterator[bytes]:
        yield b"01234567"[start:end]

    async def put(self, path: str, data: bytes | str, *, content_type: str | None = None) -> None:
        pass

    async def put_stream(self, path: str, chunks: Any, *, content_type: str | None = None) -> None:
        pass

    async def exists(self, path: str) -> bool:
        return True

    async def delete(self, path: str) -> None:
        pass

    async def copy(self, src: str, dst: str) -> None:
        pass

    async def move(self, src: str, dst: str) -> None:
        pass

    async def list(self, prefix: str = "") -> builtins.list[str]:
        return []

    def url(self, path: str) -> str:
        return f"/{path}"

    def temporary_url(
        self, path: str, expires_in: Any, *, filename: str | None = None
    ) -> SignedRequest:
        return SignedRequest(
            url="https://example.invalid/get",
            method="GET",
            headers={},
            expires_at=self._modified,
        )

    def temporary_upload_url(self, path: str, expires_in: Any, **kwargs: Any) -> SignedRequest:
        return SignedRequest(
            url="https://example.invalid/upload",
            method="PUT",
            headers={},
            expires_at=self._modified,
        )


async def test_storage_range_truncation_conditionals_multipart_and_contracts(
    tmp_path: Path,
) -> None:
    await contract_disk_operations(LocalDisk(tmp_path))
    await contract_disk_operations(MemoryDisk())
    await contract_disk_operations(StorageFake())

    from obstore.store import MemoryStore as ObMemoryStore

    s3_mem = S3Disk(S3Config(bucket="test"))
    s3_mem._store = ObMemoryStore()
    await s3_mem.put("data.bin", b"0123456789")
    assert await s3_mem.get_range("data.bin", 10, 15) == b""

    mem = MemoryDisk()
    await mem.put("file.txt", b"0123456789abcdef", content_type="text/plain")
    shrinking = _ShrinkingDisk(etag=None)

    def routes(r: Router) -> None:
        r.get("/mem", lambda req: disk_file(mem, "file.txt", request=req))
        r.post("/mem", lambda req: disk_file(mem, "file.txt", request=req))
        r.get("/shrink", lambda req: disk_file(shrinking, "a.bin", request=req))
        r.get(
            "/badct",
            lambda req: disk_file(mem, "file.txt", content_type="text/plain\r\nX: 1", request=req),
        )

    app = App(Options(routes=Routes(web=routes)))
    async with TestClient(app) as client:
        full = await client.get("/mem")
        full.assert_status(200)
        lm = full.headers["last-modified"]
        r_ok = await client.get("/mem", headers={"Range": "bytes=0-3", "If-Range": lm})
        r_ok.assert_status(206)
        assert r_ok.content == b"0123"
        r_stale = await client.get(
            "/mem",
            headers={"Range": "bytes=0-3", "If-Range": "Wed, 01 Jan 2020 00:00:00 GMT"},
        )
        r_stale.assert_status(200)
        r_416 = await client.get("/mem", headers={"Range": "bytes=999-1000"})
        r_416.assert_status(416)
        assert "last-modified" not in r_416.headers
        assert "content-encoding" not in r_416.headers

        m1 = await client.get("/mem", headers={"Range": "bytes=0-1, 4-5"})
        m2 = await client.get("/mem", headers={"Range": "bytes=0-1, 4-5"})
        m1.assert_status(206)
        m2.assert_status(206)
        assert m1.headers["content-type"] != m2.headers["content-type"]

        # If-None-Match: * with no ETag -> 304 on GET, 412 on POST
        inm_get = await client.get("/shrink", headers={"If-None-Match": "*"})
        inm_get.assert_status(304)
        inm_post = await client.post("/mem", headers={"If-None-Match": "*"})
        inm_post.assert_status(412)

        with pytest.raises(RuntimeError, match="shorter than expected"):
            await client.get("/shrink", headers={"Range": "bytes=0-15"})
        with pytest.raises(RuntimeError, match="shorter than expected"):
            await client.get("/shrink", headers={"Range": "bytes=0-9, 10-15"})
        bad_ct = await client.get("/badct", headers={"Range": "bytes=0-1, 4-5"})
        bad_ct.assert_status(500)


async def test_process_pipeline_duplicates_cancellation_and_boundaries(tmp_path: Path) -> None:
    marker = tmp_path / "slow-finished"
    with pytest.raises(ValueError, match="Duplicate pool key"):
        await process.pool(lambda p: (p.as_("dup").shell("exit 1"), p.as_("dup").shell("exit 0")))
    with pytest.raises(ValueError, match="at least one step"):
        await process.pipe([])
    assert len(await process.pool([])) == 0
    bad_arg: Any = bytearray(b"echo")
    with pytest.raises(TypeError):
        await process.pipe(lambda p: p.command(bad_arg))
    with pytest.raises(TypeError):
        await process.pool(lambda p: p.command(bad_arg))
    with pytest.raises(TypeError):
        await process.pipe([bad_arg])
    with pytest.raises(TypeError):
        await process.pool([bad_arg])
    bad_str: Any = "echo hi"
    with pytest.raises(TypeError):
        await process.pipe(lambda p: p.command(bad_str))

    t0 = time.monotonic()
    with pytest.raises(FileNotFoundError):
        await process.pool(
            {
                "missing": ["definitely-no-such-binary-karu-xyz"],
                "slow": ["sh", "-c", f"sleep 2 && touch {marker}"],
            }
        )
    assert time.monotonic() - t0 < 1.5
    assert not marker.exists()


async def test_reverb_channel_hub_guards_and_authorizer_signatures() -> None:
    hub = ChannelHub()
    hub.authorize("private-chat", lambda ws: True)
    hub.authorize("orders.{order_id}", lambda *args: args[1] == "42")
    hub.authorize("teams.{team}", lambda **kw: kw.get("team") == "core")

    class _FakeWS:
        def __init__(self, on_send: Any = None) -> None:
            self.sent: list[dict[str, Any]] = []
            self._on_send = on_send

        async def send_json(self, payload: dict[str, Any]) -> None:
            if self._on_send is not None:
                self._on_send()
            self.sent.append(payload)

    ws1 = _FakeWS()
    assert await hub.can_subscribe("private-chat", ws1) is True
    assert await hub.can_subscribe("private-chat\n", ws1) is False
    assert await hub.can_subscribe("orders.42", ws1) is True
    assert await hub.can_subscribe("orders.42\n", ws1) is False
    assert await hub.can_subscribe("teams.core", ws1) is True
    assert await hub.can_subscribe("teams.other", ws1) is False

    ws2 = _FakeWS()
    ws3 = _FakeWS()
    hub.subscribe("room.1", ws1)
    hub.subscribe("room.1", ws2)
    hub.subscribe("room.1", ws3)
    sent = await hub.broadcast("room.1", "msg", {"ok": 1}, exclude=(w for w in [ws1]))
    assert sent == 2
    await hub.flush()
    assert ws1.sent == []
    assert len(ws2.sent) == 1 and len(ws3.sent) == 1

    hub2 = ChannelHub()
    late = _FakeWS()
    first = _FakeWS(on_send=lambda: hub2.unsubscribe("room.1", late))
    hub2.subscribe("room.1", first)
    hub2.subscribe("room.1", late)
    assert await hub2.broadcast("room.1", "evt", 1) == 2  # queued for both
    await hub2.flush()
    assert len(first.sent) == 1
    assert late.sent == []  # unsubscribed before its writer ran: frame is skipped


async def test_rate_limiter_zero_limit_and_boundaries() -> None:
    limiter = RateLimiter(MemoryStore())
    with pytest.raises(ValueError):
        limiter.for_("   ", lambda _r: Limit.per_minute(1))
    with pytest.raises(ValueError):
        Throttle.named("  ")

    limiter.for_("blocked", lambda _r: Limit.per_minute(0, key="u1"))
    limiter.for_("bypass", lambda _r: None)
    limiter.for_("keyed", lambda _r: Limit.per_minute(1))

    def routes(r: Router) -> None:
        async def _ok(_req: Request) -> Response:
            return text("ok")

        r.get("/blocked", _ok).middleware(Throttle.named("blocked", limiter=limiter))
        r.get("/bypass", _ok).middleware(Throttle.named("bypass", limiter=limiter))
        r.get("/keyed", _ok).middleware(
            Throttle.named(
                "keyed", limiter=limiter, key_fn=lambda req: req.query_params.get("u", "anon")
            )
        )

    app = App(Options(routes=Routes(web=routes)))
    async with TestClient(app) as client:
        (await client.get("/blocked")).assert_status(429)
        (await client.get("/bypass")).assert_status(200)
        (await client.get("/keyed?u=alice")).assert_status(200)
        (await client.get("/keyed?u=bob")).assert_status(200)
        (await client.get("/keyed?u=alice")).assert_status(429)


async def test_cache_stores_factories_and_shutdown_hooks_run_once() -> None:
    from karu._internal.errors import StartupError

    bad_opts: Any = ["bad"]
    with pytest.raises(StartupError):
        App(Options(cache_stores=bad_opts))

    app_kw = App(Options(cache_stores=lambda **kw: {"default": MemoryStore()}))
    await app_kw.cache.put("k", "v", ttl=60)
    assert await app_kw.cache.get("k") == "v"

    kw_only_factory: Any = lambda *, app: {"default": MemoryStore()}  # noqa: E731
    app_kw_only = App(Options(cache_stores=kw_only_factory))
    await app_kw_only.cache.put("k2", "v2", ttl=60)
    assert await app_kw_only.cache.get("k2") == "v2"

    def _empty_stores() -> dict[str, Any]:
        return {}

    app_empty_factory = App(
        Options(
            env=Env({"CACHE_DRIVER": "discard"}),
            cache_stores=_empty_stores,
        )
    )
    await app_empty_factory.cache.put("k3", "v3", ttl=60)
    assert await app_empty_factory.cache.get("k3") is None

    calls: list[str] = []

    class HookPkg:
        name = "hooks"

        def register(self, r: Registrar) -> None:
            r.on_shutdown(lambda: calls.append("first"))
            r.on_shutdown(lambda: calls.append("second"))

    app_hooks = App(Options(packages=[HookPkg()]))
    await app_hooks._shutdown()
    await app_hooks._shutdown()
    assert calls == ["second", "first"]


async def test_post_json_and_scoped_cookie_jar_edge_cases() -> None:
    async def echo(request: Request) -> Response:
        return json_resp(
            {"ctype": request.headers.get("content-type", ""), "body": await request.json()}
        )

    def routes(r: Router) -> None:
        r.post("/echo", echo)

    app = App(Options(routes=Routes(web=routes)))
    async with TestClient(app) as client:
        r_null = await client.post_json("/echo", None)
        assert r_null.json()["body"] is None
        assert "application/json" in r_null.json()["ctype"]

        r_empty = await client.post_json("/echo")
        assert r_empty.json()["body"] == {}
        assert "application/json" in r_empty.json()["ctype"]

        r_kw = await client.post_json("/echo", json={"a": 1})
        assert r_kw.json()["body"] == {"a": 1}

        with pytest.raises(TypeError):
            await client.post_json("/echo", {"a": 1}, json={"b": 2})
        with pytest.raises(TypeError):
            await client.post_json("/echo", {"a": 1}, content=b"x")

    now = datetime(2026, 1, 1, tzinfo=UTC)
    quoted = 'prefs="a; domain=other.example"; Path=/'
    updates = parse_cookie_expiry_updates(quoted, now, httpx2.URL("https://app.example/"))
    assert len(updates) == 1 and updates[0][0][0] == "prefs"

    jar = ScopedCookieJar(policy=http.cookiejar.DefaultCookiePolicy(rfc2965=True))
    msg = email.message.Message()
    msg["Set-Cookie2"] = (
        'good="a; domain=evil.example"; Version=1; Path=/, '
        "bad=1; Domain=evil.example; Version=1; Path=/"
    )

    class _Resp:
        def info(self) -> email.message.Message:
            return msg

    jar.extract_cookies(_Resp(), UrlRequest("https://app.example/"))
    names = {c.name for c in jar}
    assert names == {"good"}


def test_note_form_validation_edge_cases() -> None:
    import sys

    starter_dir = str(Path(__file__).resolve().parents[2] / "starter")
    if starter_dir not in sys.path:
        sys.path.insert(0, starter_dir)
    from app.handlers.notes import NoteForm

    for payload in ({}, {"title": None}, {"title": ""}, {"title": "   "}):
        with pytest.raises(PydanticValidationError) as exc_info:
            NoteForm.model_validate(payload)
        err = exc_info.value.errors()[0]
        assert err["loc"] == ("title",)
        assert "Title is required." in err["msg"]

    with pytest.raises(PydanticValidationError):
        NoteForm.model_validate({"title": 123})

    padded = " " + ("a" * 120) + " "
    assert NoteForm.model_validate({"title": padded}).title == "a" * 120


async def test_options_accepts_path_objects_and_list_processors(tmp_path: Path) -> None:
    from karu.config import read_testing_env

    views_dir = tmp_path / "views"
    views_dir.mkdir()
    (views_dir / "greet.html").write_text("Hello {{ name }}!", encoding="utf-8")

    public_dir = tmp_path / "public"
    (public_dir / "build").mkdir(parents=True)
    (public_dir / "build" / "manifest.json").write_text(
        '{"app.js": {"file": "assets/app.js", "isEntry": true}}', encoding="utf-8"
    )

    locales_dir = tmp_path / "locales"
    en_dir = locales_dir / "en" / "LC_MESSAGES"
    en_dir.mkdir(parents=True)
    (en_dir / "messages.po").write_text(
        'msgid ""\nmsgstr ""\n'
        '"Content-Type: text/plain; charset=UTF-8\\n"\n'
        '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n\n'
        'msgid "welcome"\nmsgstr "Welcome from Path!"\n',
        encoding="utf-8",
    )

    seen_events: list[str] = []

    def _capture_processor(
        _logger: Any, _method: str, event_dict: dict[str, Any]
    ) -> dict[str, Any]:
        seen_events.append(str(event_dict.get("event", "")))
        return event_dict

    processors = [_capture_processor]
    app = App(
        Options(
            env=read_testing_env({"LOG_CHANNEL": "discard"}),
            views_path=views_dir,
            public_path=public_dir,
            locales_path=locales_dir,
            log_extra_processors=processors,
        )
    )
    async with app:
        assert app.views.render("greet.html", {"name": "Karu"}) == "Hello Karu!"
        assert 'src="/build/assets/app.js"' in app.vite.tags("app.js")
        assert app.translations.path == locales_dir
        assert app.translations.catalog("en").gettext("welcome") == "Welcome from Path!"
        app.logger.info("options.path_test")
        assert "options.path_test" in seen_events
