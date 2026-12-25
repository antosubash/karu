"""Open sockets stop receiving private events once their user's access ends."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from karu import App, Options, Routes
from karu import auth as karu_auth
from karu._internal.clock import FrozenClock
from karu._internal.errors import UnauthorizedError
from karu.auth.events import LoggedIn
from karu.broadcast import (
    PresenceChannel,
    PrivateChannel,
    disconnect_user,
    remove_from_channel,
)
from karu.broadcast import routes as broadcast_routes
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.reverb import (
    ACCESS_ENDED_CLOSE,
    RECONNECT_CLOSE,
    SUBSCRIPTION_SUCCEEDED,
    authenticate_websocket,
    serve,
)
from karu.reverb.access import ACCESS_LIFETIME, EndedAccess, user_key
from karu.routing import Router
from karu.session import EncryptCookies, MemorySessionStore, StartSession
from karu.testing import TestClient, WebSocketClosed, two_apps
from karu.testing.services import require_redis
from karu.web import json_response
from karu.web.request import Request
from karu.web.response import Response
from karu.web.websocket import WebSocket


@dataclass
class _User:
    id: int
    password: str = "hash"
    token: str | None = field(default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.token

    def set_remember_token(self, token: str | None) -> None:
        self.token = token


class _Users:
    def __init__(self) -> None:
        self.rows = {1: _User(1), 2: _User(2)}

    async def find_by_id(self, user_id: int | str) -> _User | None:
        return self.rows.get(int(user_id))

    async def find_by_email(self, email: str) -> _User | None:
        return None

    async def update_remember_token(self, user: _User, raw_token: str | None) -> None:
        user.token = raw_token

    async def update_password(
        self, user: _User, hashed_password: str, *, verified: str | None = None
    ) -> bool:
        user.password = hashed_password
        return True


ROOM = "private-room.1"


def _options() -> Options:
    store = MemorySessionStore()
    users = _Users()
    members = {1, 2}

    async def login(request: Request) -> Response:
        user = await users.find_by_id(request.path_value("id"))
        assert user is not None
        await request.app.session_guard.login(request, user)
        return json_response({"ok": True})

    async def logout(request: Request) -> Response:
        await request.app.session_guard.logout(request)
        return json_response({"ok": True})

    async def password(request: Request) -> Response:
        user = await request.app.session_guard.authenticate_request(request)
        await request.app.session_guard.update_password(user, "a new password")
        return json_response({"ok": True})

    async def kick(request: Request) -> Response:
        user = await users.find_by_id(request.path_value("id"))
        assert user is not None
        members.discard(user.id)
        await remove_from_channel(PrivateChannel("room.1"), user)
        return json_response({"ok": True})

    async def change_password(_conn: Any, _message: Any) -> None:
        user = karu_auth.user(_User)
        assert user is not None
        await _conn.ws.app.session_guard.update_password(user, "a new password")

    async def own_protocol(ws: WebSocket) -> None:
        await authenticate_websocket(ws)
        await ws.accept()
        ws.app.reverb.subscribe(ROOM, ws)
        await ws.receive_json()

    def web(router: Router) -> None:
        def group(g: Router) -> None:
            g.get("/login/{id}", login)
            g.get("/logout", logout)
            g.get("/password", password)
            g.get("/kick/{id}", kick)
            broadcast_routes(g)
            g.websocket("/ws", lambda ws: serve(ws))
            g.websocket("/own", own_protocol)
            g.websocket("/password", lambda ws: serve(ws, on_message=change_password))

        router.middleware(EncryptCookies(), StartSession(store)).group(group)

    def register(r: Any) -> None:
        def member(_req: Any) -> bool:
            user = karu_auth.user()
            return user is not None and user.id in members

        r.channel(ROOM, member)
        r.channel("presence-room", lambda _req: karu_auth.check())

    return Options(
        env=read_testing_env({"APP_KEY": generate_key()}),
        routes=Routes(bare=web),
        register=register,
        users=users,
    )


@asynccontextmanager
async def _client() -> AsyncGenerator[TestClient]:
    async with TestClient(_options(), base_url="https://localhost") as client:
        yield client


async def _hello(ws: Any) -> str:
    return (await ws.receive_json())["data"]["socket_id"]


async def _subscribe(ws: Any, channel: str = ROOM, **data: Any) -> dict[str, Any]:
    await ws.send_json({"event": "karu:subscribe", "data": {"channel": channel, **data}})
    return await ws.receive_json()


async def _token(client: TestClient, socket_id: str, channel: str = ROOM) -> dict[str, Any]:
    response = await client.post(
        "/broadcasting/auth", data={"socket_id": socket_id, "channel_name": channel}
    )
    return response.assert_ok().json()


async def _assert_disconnected(ws: Any) -> None:
    with pytest.raises(WebSocketClosed) as closed:
        while True:
            assert (await ws.receive_json())["event"] != "Secret"
    assert closed.value.code == ACCESS_ENDED_CLOSE


@pytest.mark.parametrize("path", ["/logout", "/password", "/login/2"])
async def test_socket_closes_when_its_login_ends(path: str) -> None:
    async with _client() as client:
        await client.get("/login/1")
        async with client.websocket("/ws") as ws:
            await _hello(ws)
            assert (await _subscribe(ws))["event"] == SUBSCRIPTION_SUCCEEDED
            (await client.get(path)).assert_ok()
            await client.app.broadcaster.publish(ROOM, "Secret", {})
            await _assert_disconnected(ws)


async def test_password_changed_over_a_socket_closes_the_others_at_once() -> None:
    async with _client() as client:
        await client.get("/login/1")
        async with client.websocket("/ws") as ws, client.websocket("/password") as active:
            await _hello(ws)
            await _subscribe(ws)
            await _hello(active)
            await active.send_json({"event": "new-password"})
            await _assert_disconnected(ws)


async def test_logout_of_a_user_that_is_gone_closes_the_socket() -> None:
    async with _client() as client:
        users: Any = client.app.users
        await client.get("/login/1")
        async with client.websocket("/ws") as ws:
            await _hello(ws)
            await _subscribe(ws)
            del users.rows[1]
            await client.get("/logout")
            await _assert_disconnected(ws)


async def test_first_socket_with_a_check_of_its_own_stays_open() -> None:
    async def own_check(ws: WebSocket) -> None:
        karu_auth.set_current_user(_User(1))
        await serve(ws, authenticate=False)

    options = Options(routes=Routes(bare=lambda r: r.websocket("/ws", own_check)))
    env = {
        "BROADCAST_DRIVER": "redis",
        "BROADCAST_PREFIX": f"kea_{secrets.token_hex(4)}",
        "REDIS_URL": require_redis(),
    }
    async with TestClient(options, env=env) as client, client.websocket("/ws") as ws:
        await _hello(ws)
        assert (await _subscribe(ws, "news"))["event"] == SUBSCRIPTION_SUCCEEDED


async def test_quiet_channel_with_a_socket_timeout_is_not_an_outage() -> None:
    env = {
        "BROADCAST_DRIVER": "redis",
        "BROADCAST_PREFIX": f"kea_{secrets.token_hex(4)}",
        "REDIS_URL": f"{require_redis()}?socket_timeout=0.1",
    }
    options = Options(routes=Routes(bare=lambda r: r.websocket("/ws", lambda ws: serve(ws))))
    async with TestClient(options, env=env) as client, client.websocket("/ws") as ws:
        await _hello(ws)
        await asyncio.sleep(0.4)
        await ws.send_json({"event": "karu:ping"})
        assert (await ws.receive_json())["event"] == "karu:pong"


async def test_sockets_open_without_waiting_while_redis_is_down() -> None:
    env = {"BROADCAST_DRIVER": "redis", "REDIS_URL": "redis://127.0.0.1:1/0"}
    options = Options(routes=Routes(bare=lambda r: r.websocket("/ws", lambda ws: serve(ws))))
    async with TestClient(options, env=env) as client, asyncio.timeout(3):
        for _ in range(3):
            async with client.websocket("/ws") as ws:
                await _hello(ws)


async def test_dead_redis_connection_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("karu.broadcast.redis_driver.IDLE_SECONDS", 0.05)
    env = {
        "BROADCAST_DRIVER": "redis",
        "BROADCAST_PREFIX": f"kea_{secrets.token_hex(4)}",
        "REDIS_URL": require_redis(),
    }
    options = Options(routes=Routes(bare=lambda r: r.websocket("/ws", lambda ws: serve(ws))))
    async with TestClient(options, env=env) as client:
        redis = client.app.redis.from_()
        pubsub, opened = redis.pubsub, []
        monkeypatch.setattr(redis, "pubsub", lambda: opened.append(pubsub()) or opened[-1])
        async with client.websocket("/ws") as ws:
            await _hello(ws)
            await asyncio.sleep(0.3)
            assert len(opened) == 1  # Redis answers the pings

            async def lost() -> None:
                return None

            monkeypatch.setattr(opened[0], "ping", lost)
            with pytest.raises(WebSocketClosed) as closed:
                await ws.receive_json()
            assert closed.value.code == RECONNECT_CLOSE


async def test_password_changed_outside_a_request_closes_sockets_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = App(_options())
    ended: list[str] = []

    async def record(user: str, _channel: str | None) -> None:
        ended.append(user)

    async with app:
        monkeypatch.setattr(app.broadcaster.driver, "end_access", record)
        async with app.scope():
            await app.session_guard.update_password(_User(1), "a new password")
            assert ended == [user_key(_User(1))]


async def test_refused_second_login_closes_the_socket() -> None:
    async with _client() as client:
        await client.get("/login/1")
        async with client.websocket("/ws") as ws:
            await _hello(ws)
            await _subscribe(ws)

            async def refuse(_event: LoggedIn) -> None:
                raise UnauthorizedError("blocked")

            client.app.events.listen(LoggedIn, refuse)
            (await client.get("/login/1")).assert_status(401)
            await _assert_disconnected(ws)


async def test_other_users_and_a_new_login_keep_their_sockets() -> None:
    async with _client() as client:
        await client.get("/login/2")
        async with client.websocket("/ws") as other:
            await _hello(other)
            await _subscribe(other)
            client.clear_cookies()
            await client.get("/login/1")
            await client.get("/logout")
            await client.get("/login/1")
            async with client.websocket("/ws") as ws:
                await _hello(ws)
                assert (await _subscribe(ws))["event"] == SUBSCRIPTION_SUCCEEDED
                await client.app.broadcaster.publish(ROOM, "News", {})
                assert (await ws.receive_json())["event"] == "News"
            assert (await other.receive_json())["event"] == "News"


async def test_socket_opened_before_the_login_belongs_to_the_user_of_its_token() -> None:
    async with _client() as client, client.websocket("/ws") as ws:
        socket_id = await _hello(ws)
        await client.get("/login/1")
        reply = await _subscribe(ws, **await _token(client, socket_id))
        assert reply["event"] == SUBSCRIPTION_SUCCEEDED
        await client.get("/logout")
        await _assert_disconnected(ws)


async def test_token_from_before_the_logout_is_refused_after_it() -> None:
    async with _client() as client, client.websocket("/ws") as ws:
        socket_id = await _hello(ws)
        await client.get("/login/1")
        token = await _token(client, socket_id)
        await client.get("/logout")
        await ws.send_json({"event": "karu:subscribe", "data": {"channel": ROOM, **token}})
        await _assert_disconnected(ws)


async def test_channel_token_expires() -> None:
    async with _client() as client, client.websocket("/ws") as ws:
        socket_id = await _hello(ws)
        await client.get("/login/1")
        token = await _token(client, socket_id)
        client.travel(ACCESS_LIFETIME + 1)
        assert (await _subscribe(ws, **token))["event"] == "karu:subscription_error"


async def test_removal_from_a_channel_keeps_the_socket_open() -> None:
    async with _client() as client:
        await client.get("/login/1")
        async with client.websocket("/ws") as ws:
            socket_id = await _hello(ws)
            token = await _token(client, socket_id)
            await _subscribe(ws)
            await _subscribe(ws, "news")
            await client.get("/kick/1")
            assert await ws.receive_json() == {
                "channel": ROOM,
                "event": "karu:subscription_error",
                "data": {"status": 403},
            }
            await client.app.broadcaster.publish(ROOM, "Secret", {})
            await client.app.broadcaster.publish("news", "News", {})
            assert (await ws.receive_json())["event"] == "News"
            assert (await _subscribe(ws))["event"] == "karu:subscription_error"
            # A token from before the removal doesn't bring the user back.
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": ROOM, **token}})
            await _assert_disconnected(ws)


async def test_access_that_ends_during_the_check_is_refused() -> None:
    async with _client() as client:
        app, user = client.app, _User(1)

        async def slow(_req: Any) -> bool:
            await remove_from_channel("private-slow", user)
            return True

        app.reverb.authorize("private-slow", slow)
        await client.get("/login/1")
        async with client.websocket("/ws") as ws:
            await _hello(ws)
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": "private-slow"}})
            await _assert_disconnected(ws)
        assert app.reverb.channels() == []


async def test_login_that_ends_during_the_handshake_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _client() as client:
        await client.get("/login/1")
        hub = client.app.reverb
        connect = hub.connect

        def logout_meanwhile(ws: Any) -> Any:
            hub.end_access(user_key(_User(1)))
            return connect(ws)

        monkeypatch.setattr(hub, "connect", logout_meanwhile)
        async with client.websocket("/ws") as ws:
            await _assert_disconnected(ws)


async def test_replay_stops_when_access_ends() -> None:
    from karu.reverb import ChannelHub, HistoryWindow, subscribe_and_reply
    from karu.testing.contracts._helpers import FrameRecorder

    hub, sock = ChannelHub(), FrameRecorder()

    class _History:
        async def since(self, channel: str, since_seq: int | None) -> HistoryWindow:
            hub.end_access("ada", channel)
            return HistoryWindow(1, [(1, "Secret", {})])

    hub.history = _History()
    conn = hub.connect(sock)
    conn.users.add("ada")
    await subscribe_and_reply(hub, conn, ROOM, member=None, since_seq=0)
    await hub.flush()
    assert [frame["event"] for frame in sock.frames] == ["karu:subscription_error"]


async def test_sockets_with_a_protocol_of_their_own_are_closed_too() -> None:
    async with _client() as client:
        await client.get("/login/1")
        async with client.websocket("/own") as ws:
            await asyncio.sleep(0.05)
            await client.get("/logout")
            await _assert_disconnected(ws)


async def test_access_ends_after_the_transaction_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = App(Options(env=read_testing_env({"DB_URL": "sqlite+aiosqlite:///:memory:"})))
    ended: list[Any] = []
    monkeypatch.setattr(app.reverb, "end_access", lambda _user, channel=None: ended.append(channel))
    async with app, app.scope():
        async with app.db.transaction():
            await remove_from_channel(PresenceChannel("room"), _User(1))
            assert ended == []
        assert ended == ["presence-room"]
        with pytest.raises(RuntimeError, match="undo"):
            async with app.db.transaction():
                await disconnect_user(_User(1))
                raise RuntimeError("undo")
        assert ended == ["presence-room"]


async def test_fake_records_ended_access() -> None:
    async with _client() as client:
        await client.get("/login/1")
        with client.fake_broadcast() as fake:
            with pytest.raises(AssertionError):
                fake.assert_disconnected(_User(1))
            await client.get("/kick/1")
            fake.assert_removed_from(ROOM, _User(1))
            await client.get("/logout")
            fake.assert_disconnected(_User(1))
            with pytest.raises(AssertionError):
                fake.assert_disconnected(_User(2))


def test_ended_access_is_forgotten_after_a_while() -> None:
    clock = FrozenClock(datetime(2027, 1, 1, tzinfo=UTC))
    ended = EndedAccess(clock.now)
    ended.add("ada", None)
    clock.travel(timedelta(seconds=ACCESS_LIFETIME + 1))
    ended.add("eve", None)
    assert list(ended._ended) == [("eve", None)]


async def test_clients_connect_again_after_the_node_was_cut_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = f"kea_{secrets.token_hex(4)}"
    env = {"APP_KEY": generate_key(), "BROADCAST_DRIVER": "redis", "BROADCAST_PREFIX": prefix}
    env["REDIS_URL"] = require_redis()
    options = replace(_options(), env=None)
    async with TestClient(options, env=env, base_url="https://localhost") as client:
        redis = client.app.redis.from_()
        pubsub, opened = redis.pubsub, []
        monkeypatch.setattr(redis, "pubsub", lambda: opened.append(pubsub()) or opened[-1])
        await client.get("/login/1")
        async with client.websocket("/ws") as ws:
            await _hello(ws)
            assert (await _subscribe(ws))["event"] == SUBSCRIPTION_SUCCEEDED
            opened[0].connection._writer.transport.abort()
            with pytest.raises(WebSocketClosed) as closed:
                await ws.receive_json()
            assert closed.value.code == RECONNECT_CLOSE
        async with client.websocket("/ws") as ws:
            await _hello(ws)
            assert (await _subscribe(ws))["event"] == SUBSCRIPTION_SUCCEEDED


@pytest.mark.parametrize("path", ["/logout", "/kick/1"])
async def test_access_ends_on_every_server(path: str) -> None:
    prefix = f"kea_{secrets.token_hex(4)}"
    env = {"APP_KEY": generate_key(), "BROADCAST_DRIVER": "redis", "BROADCAST_PREFIX": prefix}
    async with two_apps(replace(_options(), env=None), env=env, redis_url=require_redis()) as (
        a,
        b,
    ):
        await a.get("/login/1")
        cookies = dict(a.cookies)
        async with b.websocket("/ws", cookies=cookies) as ws:
            await _hello(ws)
            assert (await _subscribe(ws))["event"] == SUBSCRIPTION_SUCCEEDED
            await a.get(path)
            if path == "/logout":
                await _assert_disconnected(ws)
            else:
                assert (await ws.receive_json())["event"] == "karu:subscription_error"
            await a.app.broadcaster.publish(ROOM, "Secret", {})
            await asyncio.sleep(0.1)
            assert b.app.reverb.connection_count(ROOM) == 0
