"""Regression tests: socket-id protocol, /broadcasting/auth, WS session auth, WS test client."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from karu import Options, Routes
from karu import auth as karu_auth
from karu.broadcast import PresenceChannel, to_others
from karu.broadcast import routes as broadcast_routes
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.event import dispatch
from karu.reverb import authenticate_websocket, serve
from karu.routing import Router
from karu.session import EncryptCookies, MemorySessionStore, StartSession
from karu.testing import TestClient, WebSocketClosed
from karu.web import json_response
from karu.web.request import Request
from karu.web.response import Response
from karu.web.websocket import WebSocket


@dataclass
class _User:
    id: int
    name: str
    token: str | None = field(default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return ""

    def remember_token(self) -> str | None:
        return self.token

    def set_remember_token(self, token: str | None) -> None:
        self.token = token


class _Users:
    def __init__(self) -> None:
        self.rows = {1: _User(1, "Ada"), 2: _User(2, "Linus")}

    async def find_by_id(self, user_id: int | str) -> _User | None:
        return self.rows.get(int(user_id))

    async def find_by_email(self, email: str) -> _User | None:
        return None

    async def update_remember_token(self, user: _User, raw_token: str | None) -> None:
        return None


@dataclass
class Typing:
    room: str
    who: int

    def broadcast_on(self) -> list[Any]:
        return [PresenceChannel(f"room.{self.room}")]


def _options() -> Options:
    store = MemorySessionStore()

    async def login(request: Request) -> Response:
        user = await request.app.users.find_by_id(request.path_value("id"))
        await request.app.session_guard.login(request, user)
        return json_response({"ok": True})

    async def typing(request: Request) -> Response:
        with to_others():
            await dispatch(Typing(request.path_value("room"), int(str(request.session.user_id))))
        return json_response({"ok": True})

    async def whoami_ws(ws: WebSocket) -> None:
        user = await authenticate_websocket(ws)
        await ws.accept()
        await ws.send_json({"user": getattr(user, "name", None)})

    async def ws_endpoint(ws: WebSocket) -> None:
        await serve(ws)

    def web(router: Router) -> None:
        def group(g: Router) -> None:
            g.get("/login/{id}", login)
            g.post("/rooms/{room}/typing", typing)
            broadcast_routes(g)
            g.websocket("/ws", ws_endpoint)
            g.websocket("/whoami", whoami_ws)

        router.middleware(EncryptCookies(), StartSession(store)).group(group)

    def register(r: Any) -> None:
        r.channel("private-user.{uid}", lambda _req, uid: str(karu_auth.id()) == uid)

        def presence(_req: Any, room: str) -> Any:
            user = karu_auth.user()
            return {"id": user.id, "info": {"name": user.name}} if user else False

        r.channel("presence-room.{room}", presence)

    return Options(
        env=read_testing_env({"APP_KEY": generate_key()}),
        routes=Routes(bare=web),
        register=register,
        users=_Users(),
    )


async def _connect(ws: Any) -> str:
    hello = await ws.receive_json()
    assert hello["event"] == "karu:connection_established"
    return hello["data"]["socket_id"]


async def test_websocket_handshake_resolves_session_user_through_route_middleware() -> None:
    async with TestClient(_options(), base_url="https://localhost") as client:
        async with client.websocket("/whoami") as ws:
            assert await ws.receive_json() == {"user": None}
        (await client.get("/login/1")).assert_ok()
        async with client.websocket("/whoami") as ws:
            assert await ws.receive_json() == {"user": "Ada"}


async def test_connection_established_carries_socket_id_and_protocol_basics() -> None:
    async with (
        TestClient(_options(), base_url="https://localhost") as client,
        client.websocket("/ws") as ws,
    ):
        sid = await _connect(ws)
        assert client.app.reverb.connection(sid) is not None
        await ws.send_json({"event": "karu:ping"})
        assert (await ws.receive_json())["event"] == "karu:pong"
        await ws.send_text("not json")
        assert (await ws.receive_json())["event"] == "karu:error"
        await ws.send_json({"event": "karu:subscribe", "data": {"channel": "bad:name"}})
        assert (await ws.receive_json())["event"] == "karu:error"
        await ws.send_json({"event": "karu:subscribe", "data": {"channel": "news"}})
        ok = await ws.receive_json()
        assert ok == {
            "channel": "news",
            "event": "karu_internal:subscription_succeeded",
            "data": {},
        }
        await client.app.broadcaster.publish("news", "headline", {"t": "hi"})
        assert await ws.receive_json() == {
            "channel": "news",
            "event": "headline",
            "data": {"t": "hi"},
        }
        await ws.send_json({"event": "karu:unsubscribe", "data": {"channel": "news"}})
        await ws.send_json({"event": "karu:ping"})
        assert (await ws.receive_json())["event"] == "karu:pong"
    assert client.app.reverb.connection(sid) is None


async def test_private_channel_via_ws_session_and_via_signed_http_auth() -> None:
    async with TestClient(_options(), base_url="https://localhost") as client:
        # Guest: private channel denied on the socket.
        async with client.websocket("/ws") as ws:
            await _connect(ws)
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": "private-user.1"}})
            denied = await ws.receive_json()
            assert denied["event"] == "karu:subscription_error"
        (await client.get("/login/1")).assert_ok()
        # Session user resolved on the handshake: the same authorizer allows it.
        async with client.websocket("/ws") as ws:
            await _connect(ws)
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": "private-user.1"}})
            assert (await ws.receive_json())["event"] == "karu_internal:subscription_succeeded"

        # Signed-token flow: POST /broadcasting/auth runs through the web middleware.
        async with client.websocket("/ws", cookies={"karu_session": "x"}) as ws:
            sid = await _connect(ws)
            bad = await client.post(
                "/broadcasting/auth", data={"socket_id": sid, "channel_name": "private-user.2"}
            )
            bad.assert_status(403)
            (await client.post("/broadcasting/auth", data={"socket_id": "nope"})).assert_status(400)
            good = await client.post(
                "/broadcasting/auth", data={"socket_id": sid, "channel_name": "private-user.1"}
            )
            good.assert_ok()
            token = good.json()["auth"]
            sub = {"channel": "private-user.1", "auth": "0" * 64}
            await ws.send_json({"event": "karu:subscribe", "data": sub})
            assert (await ws.receive_json())["event"] == "karu:subscription_error"
            sub["auth"] = token
            await ws.send_json({"event": "karu:subscribe", "data": sub})
            assert (await ws.receive_json())["event"] == "karu_internal:subscription_succeeded"


async def test_presence_roster_member_events_and_to_others_over_http() -> None:
    async with TestClient(_options(), base_url="https://localhost") as client:
        (await client.get("/login/1")).assert_ok()
        async with client.websocket("/ws") as ada:
            ada_sid = await _connect(ada)
            await ada.send_json({"event": "karu:subscribe", "data": {"channel": "presence-room.a"}})
            joined = await ada.receive_json()
            assert joined["data"]["presence"]["ids"] == ["1"]

            # Linus signs a presence subscription via HTTP (separate session).
            client.clear_cookies()
            (await client.get("/login/2")).assert_ok()
            async with client.websocket("/ws", cookies={}) as linus:
                linus_sid = await _connect(linus)
                auth = await client.post(
                    "/broadcasting/auth",
                    data={"socket_id": linus_sid, "channel_name": "presence-room.a"},
                )
                body = auth.assert_ok().json()
                await linus.send_json(
                    {
                        "event": "karu:subscribe",
                        "data": {
                            "channel": "presence-room.a",
                            "auth": body["auth"],
                            "channel_data": body["channel_data"],
                        },
                    }
                )
                roster = (await linus.receive_json())["data"]["presence"]
                assert sorted(roster["ids"]) == ["1", "2"]
                assert roster["hash"]["2"] == {"name": "Linus"}
                added = await ada.receive_json()
                assert added["event"] == "karu_internal:member_added"
                assert added["data"] == {"id": "2", "info": {"name": "Linus"}}

                # Linus types: everyone but Linus's own tab hears it.
                resp = await client.post("/rooms/a/typing", headers={"X-Socket-ID": linus_sid})
                resp.assert_ok()
                heard = await ada.receive_json()
                assert heard["event"] == "Typing" and heard["data"]["who"] == 2
                await linus.send_json({"event": "karu:ping"})
                assert (await linus.receive_json())["event"] == "karu:pong"
            removed = await ada.receive_json()
            assert removed["event"] == "karu_internal:member_removed"
            assert removed["data"]["id"] == "2"
            assert ada_sid != linus_sid


async def test_websocket_test_client_reports_rejections_and_closes() -> None:
    async def reject(ws: WebSocket) -> None:
        await ws.close(code=4003)

    async def echo(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_json(await ws.receive_json())

    def web(router: Router) -> None:
        router.websocket("/reject", reject)
        router.websocket("/echo", echo)

    async with TestClient(Options(routes=Routes(bare=web))) as client:
        with pytest.raises(WebSocketClosed) as info:
            async with client.websocket("/reject"):
                pass
        assert info.value.code == 4003
        with pytest.raises(WebSocketClosed):
            async with client.websocket("/missing"):
                pass
        async with client.websocket("/echo") as ws:
            await ws.send_json({"a": 1})
            assert await ws.receive_json() == {"a": 1}
            with pytest.raises(WebSocketClosed) as closed:
                await ws.receive_json()
            assert closed.value.code == 1000


async def test_acting_as_authenticates_websocket_channels_and_disconnect_user() -> None:
    from karu.broadcast import disconnect_user
    from karu.reverb import ACCESS_ENDED_CLOSE
    from karu.reverb.access import user_key

    async with TestClient(_options(), base_url="https://localhost") as client:
        ada = _User(1, "Ada")

        with client.acting_as(ada):
            async with client.websocket("/whoami") as ws:
                assert await ws.receive_json() == {"user": "Ada"}

            async with client.websocket("/ws") as ws:
                sid = await _connect(ws)
                conn = client.app.reverb.connection(sid)
                assert conn is not None
                assert conn.user == user_key(ada)

                await ws.send_json(
                    {"event": "karu:subscribe", "data": {"channel": "private-user.1"}}
                )
                assert (await ws.receive_json())["event"] == "karu_internal:subscription_succeeded"

                await ws.send_json(
                    {"event": "karu:subscribe", "data": {"channel": "private-user.2"}}
                )
                assert (await ws.receive_json())["event"] == "karu:subscription_error"

                await ws.send_json(
                    {"event": "karu:subscribe", "data": {"channel": "presence-room.a"}}
                )
                joined = await ws.receive_json()
                assert joined["event"] == "karu_internal:subscription_succeeded"
                assert joined["data"]["presence"]["ids"] == ["1"]

                async with client.scope():
                    await disconnect_user(ada)

                with pytest.raises(WebSocketClosed) as closed:
                    await ws.receive_json()
                assert closed.value.code == ACCESS_ENDED_CLOSE

        # After leaving acting_as(), guest WebSockets must still be unauthenticated.
        async with client.websocket("/whoami") as ws:
            assert await ws.receive_json() == {"user": None}
        async with client.websocket("/ws") as ws:
            await _connect(ws)
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": "private-user.1"}})
            assert (await ws.receive_json())["event"] == "karu:subscription_error"


async def test_acting_as_authenticates_via_guarded_websocket() -> None:
    from karu.broadcast import disconnect_user
    from karu.reverb import ACCESS_ENDED_CLOSE

    async def ws_endpoint(ws: WebSocket) -> None:
        await serve(ws)

    def bare(router: Router) -> None:
        token_guard = karu_auth.via(lambda _req: None)
        router.middleware(token_guard).websocket("/ws", ws_endpoint)

    def register(r: Any) -> None:
        r.channel("private-user.{uid}", lambda _req, uid: str(karu_auth.id()) == uid)

    opts = Options(
        env=read_testing_env({"APP_KEY": generate_key()}),
        routes=Routes(bare=bare),
        register=register,
    )
    ada = _User(1, "Ada")
    async with TestClient(opts, base_url="https://localhost") as client:
        with pytest.raises(WebSocketClosed) as rejected:
            async with client.websocket("/ws"):
                pass
        assert rejected.value.code == 1008

        with client.acting_as(ada):
            async with client.websocket("/ws") as ws:
                await _connect(ws)
                await ws.send_json(
                    {"event": "karu:subscribe", "data": {"channel": "private-user.1"}}
                )
                assert (await ws.receive_json())["event"] == "karu_internal:subscription_succeeded"
                async with client.scope():
                    await disconnect_user(ada)
                with pytest.raises(WebSocketClosed) as closed:
                    await ws.receive_json()
                assert closed.value.code == ACCESS_ENDED_CLOSE


async def test_acting_as_authenticates_websocket_without_users_provider() -> None:
    async def ws_endpoint(ws: WebSocket) -> None:
        await serve(ws)

    def web(router: Router) -> None:
        router.websocket("/ws", ws_endpoint)

    def register(r: Any) -> None:
        r.channel("private-user.{uid}", lambda _req, uid: str(karu_auth.id()) == uid)

    opts = Options(
        env=read_testing_env({"APP_KEY": generate_key()}),
        routes=Routes(web=web),
        register=register,
    )
    ada = _User(42, "Ada")
    async with TestClient(opts, base_url="https://localhost") as client:
        # Without acting_as(), guest cannot subscribe to private channel
        async with client.websocket("/ws") as ws:
            await _connect(ws)
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": "private-user.42"}})
            assert (await ws.receive_json())["event"] == "karu:subscription_error"

        # With acting_as(user) and NO Options(users=...), channel authorizer sees the user
        with client.acting_as(ada):
            async with client.websocket("/ws") as ws:
                await _connect(ws)
                await ws.send_json(
                    {"event": "karu:subscribe", "data": {"channel": "private-user.42"}}
                )
                assert (await ws.receive_json())["event"] == "karu_internal:subscription_succeeded"

                await ws.send_json(
                    {"event": "karu:subscribe", "data": {"channel": "private-user.99"}}
                )
                assert (await ws.receive_json())["event"] == "karu:subscription_error"
