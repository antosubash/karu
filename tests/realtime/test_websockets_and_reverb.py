"""Tests for Issue #20: ASGI WebSocket routing and in-process Reverb ChannelHub."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Any

import uvicorn
import websockets

from karu import App, Options, Routes, services_of
from karu._internal.scope import require_app
from karu.config.env import Env
from karu.reverb import ChannelHub, ChannelMember, Reverb
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Request, Response, WebSocket, WebSocketDisconnect, text


@dataclass(frozen=True)
class _GreetingService:
    prefix: str


class _FakeSocket:
    def __init__(self, *, fail_send: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self._fail_send = fail_send

    async def send_json(self, data: Any) -> None:
        if self._fail_send:
            raise RuntimeError("socket closed")
        self.sent.append(data)


async def _run_ws_asgi(
    app: App,
    path: str,
    messages: list[dict[str, Any]],
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
    scheme: str = "ws",
    client: tuple[str, int] = ("127.0.0.1", 54321),
) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []
    queue = iter(messages)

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
        "headers": headers or [(b"host", b"localhost")],
        "client": client,
    }
    await app(scope, receive, send)
    return sent


def test_router_websocket_groups_domains_constraints_and_route_list() -> None:
    async def ws_handler(ws: WebSocket) -> None:
        await ws.close()

    async def http_handler(_r: Request) -> Response:
        return text("http")

    router = Router()
    router.any("/only-http", http_handler)
    router.get("/shared", http_handler)
    router.prefix("/ws").domain("realtime.example.com").name("ws.").where(
        "room", r"[a-z0-9-]+"
    ).middleware("noop").websocket("/rooms/{room}", ws_handler).name("room")
    router.websocket("/shared", ws_handler).name("shared.ws")

    compiled = router.compile()
    assert compiled.match("WEBSOCKET", "/only-http").kind == "not_found"
    assert compiled.match("GET", "/ws/rooms/general", host="realtime.example.com").kind == (
        "not_found"
    )
    assert compiled.match("GET", "/shared").kind == "match"
    ws_match = compiled.match("WEBSOCKET", "/shared")
    assert ws_match.kind == "match"
    assert ws_match.route is not None
    assert ws_match.route.name == "shared.ws"

    room_match = compiled.match("WEBSOCKET", "/ws/rooms/alpha-1", host="realtime.example.com")
    assert room_match.kind == "match"
    assert room_match.params == {"room": "alpha-1"}
    assert room_match.route is not None
    assert room_match.route.name == "ws.room"
    assert room_match.route.middleware == ("noop",)

    assert (
        compiled.match("WEBSOCKET", "/ws/rooms/BAD!", host="realtime.example.com").kind
        == "not_found"
    )
    assert compiled.match("WEBSOCKET", "/ws/rooms/alpha-1", host="other.example.com").kind == (
        "not_found"
    )


async def test_route_list_displays_ws_cleanly() -> None:
    async def ws_handler(ws: WebSocket) -> None:
        await ws.close()

    def web_routes(r: Router) -> None:
        r.websocket("/live/{channel}", ws_handler).name("live.ws")

    app = App(Options(routes=Routes(web=web_routes)))
    async with TestClient(app) as client:
        table_res = await client.command().run("route:list")
        assert table_res.exit_code == 0
        assert "WS" in table_res.output
        assert "/live/{channel}" in table_res.output

        json_res = await client.command().run("route:list", "--json")
        assert json_res.exit_code == 0
        rows = json.loads(json_res.output)
        ws_row = next(row for row in rows if row["name"] == "live.ws")
        assert ws_row["methods"] == "WS"


async def test_websocket_unmatched_closes_1000_and_http_get_is_404() -> None:
    async def ws_handler(ws: WebSocket) -> None:
        await ws.accept()
        await ws.close()

    def web_routes(r: Router) -> None:
        r.websocket("/chat", ws_handler)

    app = App(Options(routes=Routes(web=web_routes)))
    async with TestClient(app) as client:
        res = await client.get("/chat")
        res.assert_not_found()

    sent = await _run_ws_asgi(app, "/missing", [{"type": "websocket.connect"}])
    assert sent == [{"type": "websocket.close", "code": 1000}]


async def test_websocket_pre_accept_rejection_unit_scope_proxy_and_disconnect() -> None:
    captured: dict[str, Any] = {}
    reported: list[tuple[BaseException, dict[str, Any]]] = []

    class _RecordingReporter:
        async def report(self, exc: BaseException, **context: Any) -> None:
            reported.append((exc, context))

    async def reject_ws(ws: WebSocket) -> None:
        await ws.close(code=4403)

    async def scoped_ws(ws: WebSocket) -> None:
        captured["same_app"] = require_app("test") is ws.app
        captured["service_prefix"] = services_of(_GreetingService).prefix
        captured["room"] = ws.path_value("room")
        captured["path_params"] = dict(ws.path_params)
        captured["ip"] = ws.ip
        captured["is_secure"] = ws.is_secure
        captured["host"] = ws.host
        await ws.accept()
        await ws.send_json(
            {"hello": f"{services_of(_GreetingService).prefix}:{ws.path_value('room')}"}
        )
        msg = await ws.receive_text()
        captured["received"] = msg

    async def failing_ws(ws: WebSocket) -> None:
        await ws.accept()
        raise RuntimeError("boom")

    def web_routes(r: Router) -> None:
        r.websocket("/private", reject_ws)
        r.websocket("/rooms/{room}", scoped_ws)
        r.websocket("/boom", failing_ws)

    app = App(
        Options(
            routes=Routes(web=web_routes),
            services=[_GreetingService("hi")],
            env=Env({"APP_ENV": "testing", "TRUSTED_PROXIES": "127.0.0.1"}),
        )
    )
    app_any: Any = app
    app_any.error_reporter = _RecordingReporter()

    rejected = await _run_ws_asgi(app, "/private", [{"type": "websocket.connect"}])
    assert len(rejected) == 1
    assert rejected[0]["type"] == "websocket.close"
    assert rejected[0]["code"] == 4403

    accepted = await _run_ws_asgi(
        app,
        "/rooms/lobby",
        [
            {"type": "websocket.connect"},
            {"type": "websocket.receive", "text": "ping"},
        ],
        headers=[
            (b"host", b"example.test"),
            (b"x-forwarded-for", b"203.0.113.9"),
            (b"x-forwarded-proto", b"https"),
        ],
        client=("127.0.0.1", 12345),
    )
    assert accepted[0]["type"] == "websocket.accept"
    assert json.loads(accepted[1]["text"]) == {"hello": "hi:lobby"}
    assert accepted[-1] == {"type": "websocket.close", "code": 1000}
    assert captured == {
        "same_app": True,
        "service_prefix": "hi",
        "room": "lobby",
        "path_params": {"room": "lobby"},
        "ip": "203.0.113.9",
        "is_secure": True,
        "host": "example.test",
        "received": "ping",
    }

    # Client disconnect mid-handler exits cleanly without error reporting.
    disconnected = await _run_ws_asgi(
        app,
        "/rooms/lobby",
        [
            {"type": "websocket.connect"},
            {"type": "websocket.disconnect", "code": 1001},
        ],
    )
    assert disconnected[0]["type"] == "websocket.accept"
    assert reported == []

    # Unhandled exception reports and closes with 1011.
    failed = await _run_ws_asgi(app, "/boom", [{"type": "websocket.connect"}])
    assert failed[0]["type"] == "websocket.accept"
    assert failed[-1] == {"type": "websocket.close", "code": 1011}
    assert len(reported) == 1
    assert isinstance(reported[0][0], RuntimeError)
    assert reported[0][1]["phase"] == "websocket"


async def test_channel_hub_auth_presence_broadcast_exclude_and_dead_cleanup() -> None:
    hub = Reverb()
    assert hub.hub is hub
    hub_a = ChannelHub()
    hub_b = ChannelHub()

    hub.authorize("orders.{order_id}", lambda _ws, order_id: order_id == "42")

    async def presence_auth(_ws: Any, room: str) -> dict[str, Any]:
        return {"id": "u1", "room": room}

    hub.authorize("presence-chat.{room}", presence_auth)

    ws1 = _FakeSocket()
    ws2 = _FakeSocket()
    ws_dead = _FakeSocket(fail_send=True)

    assert await hub.can_subscribe("public-news", ws1) is True
    assert await hub.can_subscribe("private-secret", ws1) is False
    assert await hub.can_subscribe("orders.42", ws1) is True
    assert await hub.can_subscribe("orders.99", ws1) is False
    assert await hub.can_subscribe("presence-chat.dev", ws1) == {"id": "u1", "room": "dev"}

    m1 = ChannelMember(id="u1", info={"name": "Alice"})
    m2 = ChannelMember(id="u2", info={"name": "Bob"})
    hub.subscribe("room.1", ws1, member=m1)
    hub.subscribe("room.1", ws2, member=m2)
    hub.subscribe("room.1", ws_dead)
    hub.subscribe("room.2", ws_dead)
    # Second tab for Alice deduplicates in presence roster while increasing connection_count.
    ws1_tab2 = _FakeSocket()
    hub.subscribe("room.1", ws1_tab2, member=m1)

    assert hub.channels() == ["room.1", "room.2"]
    assert hub.connection_count("room.1") == 4
    assert [m.id for m in hub.members("room.1")] == ["u1", "u2"]

    queued_count = await hub.broadcast("room.1", "msg.new", {"text": "hi"}, exclude=ws1)
    assert queued_count == 3  # queued for ws2, ws1_tab2 and ws_dead (ws1 excluded)
    await hub.flush()  # writers deliver; ws_dead's failed send prunes it from every channel
    assert ws1.sent == []
    assert ws2.sent == [{"channel": "room.1", "event": "msg.new", "data": {"text": "hi"}}]
    assert ws1_tab2.sent == [{"channel": "room.1", "event": "msg.new", "data": {"text": "hi"}}]
    assert hub.channels() == ["room.1"]  # ws_dead removed from room.2 too, pruning empty channel
    assert hub.connection_count("room.1") == 3

    hub.unsubscribe("room.1", ws1_tab2)
    hub.disconnect(ws1)
    hub.disconnect(ws2)
    assert hub.channels() == []
    assert hub.connection_count("room.1") == 0

    # Zero global state: separate ChannelHub instances are completely isolated.
    hub_a.subscribe("iso", ws1)
    assert hub_a.connection_count("iso") == 1
    assert hub_b.connection_count("iso") == 0


async def test_live_uvicorn_websocket_handshake_and_echo() -> None:
    hub = ChannelHub()

    async def echo_ws(ws: WebSocket) -> None:
        await ws.accept()
        hub.subscribe(f"echo.{ws.path_value('id')}", ws)
        try:
            while True:
                data = await ws.receive_text()
                await hub.broadcast(f"echo.{ws.path_value('id')}", "echo", data)
        except WebSocketDisconnect:
            hub.disconnect(ws)

    def web_routes(r: Router) -> None:
        r.websocket("/echo/{id}", echo_ws)

    app = App(Options(routes=Routes(web=web_routes), env=Env({"APP_URL": "http://127.0.0.1"})))

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(16)

    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="error", ws="websockets-sansio"
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                task.result()
            await asyncio.sleep(0.02)
        async with websockets.connect(f"ws://127.0.0.1:{port}/echo/7") as client_ws:
            await client_ws.send("hello karu")
            raw = await asyncio.wait_for(client_ws.recv(), timeout=5.0)
            assert json.loads(raw) == {
                "channel": "echo.7",
                "event": "echo",
                "data": "hello karu",
            }
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=5.0)
        sock.close()
    assert hub.connection_count("echo.7") == 0
