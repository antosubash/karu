"""Regression tests for SEC-04 (reverb middleware rejection) and SEC-10 (Reverb bounds)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from karu import Options, Routes
from karu.auth import Authenticate, via
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.rate import Throttle
from karu.reverb import ChannelHub, HandshakeRejectedError, authenticate_websocket, serve
from karu.reverb.commands import build_reverb_asgi_app
from karu.routing import Router
from karu.session import EncryptCookies, MemorySessionStore, StartSession
from karu.testing import TestClient
from karu.testing.websocket import WebSocketClosed
from karu.web import Request, Response, WebSocket, json_response


@dataclass
class _User:
    id: int
    name: str

    def auth_id(self) -> int:
        return self.id

    def auth_email(self) -> str:
        return f"u{self.id}@example.com"

    def auth_password(self) -> str:
        return ""

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        del token


class _Users:
    def __init__(self) -> None:
        self._users = {1: _User(1, "Ada")}

    async def find_by_id(self, user_id: Any) -> _User | None:
        try:
            return self._users.get(int(user_id))
        except (TypeError, ValueError):
            return None

    async def find_by_email(self, email: str) -> _User | None:
        del email
        return None

    async def update_password(self, user: _User, hashed_password: str) -> None:
        del user, hashed_password

    async def update_remember_token(self, user: _User, token: str | None) -> None:
        del user, token


# ---------------------------------------------------------------------------
# SEC-04: reverb.serve() enforces middleware rejections before ws.accept()
# ---------------------------------------------------------------------------


async def test_sec04_reverb_serve_enforces_authenticate_viaguard_and_throttle() -> None:
    store = MemorySessionStore()

    async def login(request: Request) -> Response:
        user = await request.app.users.find_by_id(1)
        await request.app.session_guard.login(request, user)
        return json_response({"ok": True})

    async def ws_endpoint(ws: WebSocket) -> None:
        await serve(ws)

    def bare(router: Router) -> None:
        def group(g: Router) -> None:
            g.get("/login", login)
            g.middleware(Authenticate(redirect_to="/login")).websocket("/ws/auth", ws_endpoint)
            g.middleware(via(lambda _r: None)).websocket("/ws/guard", ws_endpoint)
            g.middleware(Throttle(1, 60)).websocket("/ws/throttled", ws_endpoint)
            g.websocket("/ws/guest-ok", ws_endpoint)

        router.middleware(EncryptCookies(), StartSession(store)).group(group)

    opts = Options(
        env=read_testing_env({"APP_KEY": generate_key()}),
        routes=Routes(bare=bare),
        users=_Users(),
    )
    async with TestClient(opts, base_url="https://localhost") as client:
        # Guest rejected by Authenticate() (302 redirect -> closed 1008 before accept).
        with pytest.raises(WebSocketClosed) as exc_auth:
            async with client.websocket("/ws/auth"):
                pass
        assert exc_auth.value.code == 1008

        # Guest rejected by via(...) (401 HttpError -> closed 1008 before accept).
        with pytest.raises(WebSocketClosed) as exc_guard:
            async with client.websocket("/ws/guard"):
                pass
        assert exc_guard.value.code == 1008

        # Guest-tolerant route (only EncryptCookies + StartSession) still succeeds!
        async with client.websocket("/ws/guest-ok") as ws_guest:
            assert ws_guest.accepted is True
            hello = await ws_guest.receive_json()
            assert hello["event"] == "karu:connection_established"

        # Throttle allows 1st connection and rejects 2nd with 1008 before accept.
        async with client.websocket("/ws/throttled") as ws_t1:
            assert ws_t1.accepted is True
            await ws_t1.receive_json()
        with pytest.raises(WebSocketClosed) as exc_throttle:
            async with client.websocket("/ws/throttled"):
                pass
        assert exc_throttle.value.code == 1008

        # After logging in, Authenticate() allows the WebSocket handshake!
        (await client.get("/login")).assert_ok()
        async with client.websocket("/ws/auth") as ws_authed:
            assert ws_authed.accepted is True
            hello = await ws_authed.receive_json()
            assert hello["event"] == "karu:connection_established"


# ---------------------------------------------------------------------------
# SEC-10: Reverb max_frame_bytes and max_channels_per_connection bounds
# ---------------------------------------------------------------------------


async def test_sec10_reverb_frame_size_and_channel_subscription_bounds() -> None:
    hub = ChannelHub(max_channels_per_connection=2)

    async def ws_endpoint(ws: WebSocket) -> None:
        await serve(ws, hub=hub, max_frame_bytes=128)

    def bare(router: Router) -> None:
        router.websocket("/ws", ws_endpoint)

    async with TestClient(Options(routes=Routes(bare=bare))) as client:
        # Channel subscription cap: 2 allowed, 3rd emits karu:error with code 4009.
        async with client.websocket("/ws") as ws:
            await ws.receive_json()  # connection_established
            for ch in ("ch-1", "ch-2"):
                await ws.send_json({"event": "karu:subscribe", "data": {"channel": ch}})
                reply = await ws.receive_json()
                assert reply["event"] == "karu_internal:subscription_succeeded"
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": "ch-3"}})
            err = await ws.receive_json()
            assert err["event"] == "karu:error"
            assert err["data"]["code"] == 4009

        # Oversized frame closes socket with 1009 (Message Too Big).
        async with client.websocket("/ws") as ws_big:
            await ws_big.receive_json()  # connection_established
            await ws_big.send_text("x" * 200)
            with pytest.raises(WebSocketClosed) as exc_big:
                await ws_big.receive_text()
            assert exc_big.value.code == 1009

        # Exact UTF-8 byte limit passes; multi-byte UTF-8 exceeding byte limit closes 1009.
        async with client.websocket("/ws") as ws_utf8:
            await ws_utf8.receive_json()
            # Re-subscribing to an existing channel at limit succeeds; unsubscribe frees a slot.
            for ch in ("ch-a", "ch-b"):
                await ws_utf8.send_json({"event": "karu:subscribe", "data": {"channel": ch}})
                assert (await ws_utf8.receive_json())[
                    "event"
                ] == "karu_internal:subscription_succeeded"
            await ws_utf8.send_json({"event": "karu:subscribe", "data": {"channel": "ch-a"}})
            assert (await ws_utf8.receive_json())["event"] == "karu_internal:subscription_succeeded"
            await ws_utf8.send_json({"event": "karu:unsubscribe", "data": {"channel": "ch-b"}})
            await ws_utf8.send_json({"event": "karu:subscribe", "data": {"channel": "ch-c"}})
            assert (await ws_utf8.receive_json())["event"] == "karu_internal:subscription_succeeded"

            # Exact 128-byte UTF-8 frame stays open (ignored as invalid JSON, not closed 1009).
            await ws_utf8.send_text("a" * 128)
            # 65 two-byte chars => len(raw)=65 <= 128, but len(raw.encode('utf-8'))=130 > 128.
            await ws_utf8.send_text("é" * 65)
            with pytest.raises(WebSocketClosed) as exc_utf8:
                await ws_utf8.receive_text()
            assert exc_utf8.value.code == 1009

    # Bounds validation rejects < 1.
    with pytest.raises(ValueError, match="max_channels_per_connection"):
        ChannelHub(max_channels_per_connection=0)
    with pytest.raises(ValueError, match="max_frame_bytes"):
        await serve(None, hub=hub, max_frame_bytes=0)


async def test_sec04_direct_authenticate_websocket_closes_1008_without_reporting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reported: list[BaseException] = []

    class _SpyReporter:
        async def report(self, exc: BaseException, **_ctx: Any) -> None:
            reported.append(exc)

    async def ws_direct(ws: WebSocket) -> None:
        await authenticate_websocket(ws)
        await ws.accept()

    def bare(router: Router) -> None:
        router.middleware(
            EncryptCookies(),
            StartSession(MemorySessionStore()),
            Authenticate(),
        ).websocket("/ws/direct", ws_direct)

    assert issubclass(HandshakeRejectedError, Exception)
    async with TestClient(
        Options(
            env=read_testing_env({"APP_KEY": generate_key()}),
            routes=Routes(bare=bare),
        )
    ) as client:
        monkeypatch.setattr(client.app, "error_reporter", _SpyReporter())
        with pytest.raises(WebSocketClosed) as exc_info:
            async with client.websocket("/ws/direct"):
                pass
        assert exc_info.value.code == 1008
        assert reported == []


async def test_sec01_reverb_standalone_app_fails_closed_without_proxies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, Any] = {}

    class _StubApp:
        reverb = ChannelHub()
        _proxies = None
        config = None
        _middleware = None
        _broadcaster = None

    asgi_app = build_reverb_asgi_app(_StubApp(), ws_path="/ws")
    sent: list[dict[str, Any]] = []
    incoming = [{"type": "websocket.connect"}, {"type": "websocket.disconnect", "code": 1000}]

    async def receive() -> dict[str, Any]:
        return incoming.pop(0) if incoming else {"type": "websocket.disconnect", "code": 1000}

    async def send(msg: dict[str, Any]) -> None:
        sent.append(msg)

    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "path": "/ws",
        "raw_path": b"/ws",
        "query_string": b"",
        "scheme": "ws",
        "client": ("198.51.100.20", 54321),
        "server": ("127.0.0.1", 8080),
        "headers": [
            (b"host", b"reverb.local"),
            (b"x-forwarded-for", b"203.0.113.99"),
            (b"x-forwarded-proto", b"https"),
            (b"x-forwarded-host", b"evil.example"),
        ],
    }

    # Patch serve_reverb briefly to inspect resolved ws proxy attributes.
    import karu.reverb.commands as reverb_cmds

    async def _capture_serve(ws: WebSocket, **_kw: Any) -> None:
        observed["ip"] = ws.ip
        observed["is_secure"] = ws.is_secure
        observed["host"] = ws.host
        await ws.close(code=1000)

    monkeypatch.setattr(reverb_cmds, "serve_reverb", _capture_serve)
    await asgi_app(scope, receive, send)

    assert observed["ip"] == "198.51.100.20"
    assert observed["is_secure"] is False
    assert observed["host"] == "reverb.local"
