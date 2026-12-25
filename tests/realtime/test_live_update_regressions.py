"""Regression tests: dropped sockets, binary frames, held frames, replay size, restarted history."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest

from karu import App, Options, Routes
from karu.broadcast import BroadcastMessage, LocalDriver, RedisDriver
from karu.broadcast.history import LocalHistory
from karu.config.env import read_testing_env
from karu.reverb import (
    MEMBER_ADDED,
    RESUME_FAILED,
    SUBSCRIPTION_SUCCEEDED,
    Access,
    ChannelAuthSigner,
    ChannelHub,
    ChannelMember,
    serve,
    subscribe_and_reply,
)
from karu.reverb.commands import build_reverb_asgi_app
from karu.routing import Router
from karu.testing import TestClient, WebSocketClosed, fake_broadcast
from karu.testing.contracts._helpers import FrameRecorder
from karu.testing.websocket import WebSocketSession


class _Sock(FrameRecorder):
    close_code: int | None = None

    async def close(self, code: int = 1000) -> None:
        self.close_code = code

    def names(self) -> list[str]:
        return [frame["event"] for frame in self.frames]


def _options(**extra: Any) -> Options:
    def web(router: Router) -> None:
        router.websocket("/ws", lambda ws: serve(ws, authenticate=False))

    return Options(env=read_testing_env({}), routes=Routes(bare=web), **extra)


async def test_socket_dropped_while_authorizing_leaves_no_ghost_member() -> None:
    async with TestClient(_options()) as client:
        hub = client.app.reverb

        async def authorize(ws: Any) -> dict[str, Any]:
            hub.disconnect(ws)  # what the slow-consumer path does while this awaits
            return {"id": "1"}

        hub.authorize("presence-room", authorize)
        async with client.websocket("/ws") as ws:
            await ws.receive_json()
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": "presence-room"}})
            with pytest.raises(WebSocketClosed):
                await ws.receive_json()
        assert hub.channels() == []
        assert await hub.roster("presence-room") == []


async def test_binary_frame_closes_the_socket_as_unsupported_data() -> None:
    async with TestClient(_options()) as client, client.websocket("/ws") as ws:
        await ws.receive_json()
        await ws.send_bytes(b"\x00")
        with pytest.raises(WebSocketClosed) as closed:
            await ws.receive_json()
        assert closed.value.code == 1003


async def test_member_joining_during_the_roster_read_arrives_after_the_reply() -> None:
    hub = ChannelHub()

    class _Presence:
        def enter(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        leave = enter

        async def settle(self, key: Any = None) -> None:
            return None

        async def members(self, channel: str) -> list[ChannelMember]:
            await hub.broadcast(channel, MEMBER_ADDED, {"id": "2", "info": {}})
            return [ChannelMember("1")]

    hub.presence = _Presence()
    sock = _Sock()
    await subscribe_and_reply(hub, hub.connect(sock), "presence-x", member=ChannelMember("1"))
    await hub.flush()
    assert sock.names() == [SUBSCRIPTION_SUCCEEDED, MEMBER_ADDED]


async def test_replay_longer_than_the_outbox_is_not_a_slow_consumer() -> None:
    hub, sock = ChannelHub(outbox_size=4), _Sock()
    driver = LocalDriver(hub, history=20)
    for n in range(20):
        await driver.publish(BroadcastMessage(("feed",), "Post", {"n": n}))
    assert driver.history is not None
    last = (await driver.history.since("feed", None)).last_seq
    await subscribe_and_reply(hub, hub.connect(sock), "feed", member=None, since_seq=last - 20)
    await hub.flush()
    assert sock.close_code is None
    assert [f["data"]["n"] for f in sock.frames[1:]] == list(range(20))


async def test_client_that_stops_reading_a_replay_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Stalled(_Sock):
        async def send_json(self, payload: dict[str, Any]) -> None:
            await asyncio.Event().wait()

    monkeypatch.setattr("karu.reverb.resume.REPLAY_STALL_SECONDS", 0.02)
    hub, sock = ChannelHub(outbox_size=4), _Stalled()
    driver = LocalDriver(hub, history=9)
    for n in range(9):
        await driver.publish(BroadcastMessage(("feed",), "Post", {"n": n}))
    assert driver.history is not None
    last = (await driver.history.since("feed", None)).last_seq
    await subscribe_and_reply(hub, hub.connect(sock), "feed", member=None, since_seq=last - 9)
    await hub.flush()
    assert sock.close_code == 4008
    assert hub.channels() == []


async def test_steady_reader_of_a_busy_socket_is_not_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Slow(_Sock):
        async def send_json(self, payload: dict[str, Any]) -> None:
            await asyncio.sleep(0.02)
            self.frames.append(payload)

    monkeypatch.setattr("karu.reverb.resume.REPLAY_STALL_SECONDS", 0.1)
    hub, sock = ChannelHub(outbox_size=4), _Slow()
    driver = LocalDriver(hub, history=15)
    for n in range(15):  # takes about 0.3s to write: longer than the stall limit
        await driver.publish(BroadcastMessage(("feed",), "Post", {"n": n}))
    assert driver.history is not None
    last = (await driver.history.since("feed", None)).last_seq
    await subscribe_and_reply(hub, hub.connect(sock), "feed", member=None, since_seq=last - 15)
    await hub.flush()
    assert sock.close_code is None and len(sock.frames) == 16


async def test_slow_client_sees_4008_even_when_the_handler_ends_first() -> None:
    async with TestClient(_options()) as client:
        hub = client.app.reverb

        async def authorize(ws: Any) -> bool:
            conn = hub.connection(ws)
            assert conn is not None
            hub.drop_slow(conn)
            return True

        hub.authorize("private-x", authorize)
        async with client.websocket("/ws") as ws:
            await ws.receive_json()
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": "private-x"}})
            with pytest.raises(WebSocketClosed) as closed:
                await ws.receive_json()
        assert closed.value.code == 4008


async def test_restarted_history_never_passes_for_the_old_sequence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def publish(driver: LocalDriver, count: int) -> int:
        for n in range(count):
            await driver.publish(BroadcastMessage(("feed",), "Post", {"n": n}))
        assert driver.history is not None
        return (await driver.history.since("feed", None)).last_seq

    seen = await publish(LocalDriver(ChannelHub(), history=10), 3)
    await asyncio.sleep(0.01)
    hub, sock = ChannelHub(), _Sock()  # the process restarts
    await publish(LocalDriver(hub, history=10), 7)
    await subscribe_and_reply(hub, hub.connect(sock), "feed", member=None, since_seq=seen)
    await hub.flush()
    assert sock.names() == [SUBSCRIPTION_SUCCEEDED, RESUME_FAILED]


async def test_local_history_forgets_idle_channels(monkeypatch: pytest.MonkeyPatch) -> None:
    from karu import dates

    now = dates.now()
    clock: Callable[[], datetime] = lambda: now  # noqa: E731
    monkeypatch.setattr("karu.broadcast.history.karu_date.now", lambda: clock())
    history = LocalHistory(5, ttl=60)
    history.append("idle", "E", {})
    now += timedelta(seconds=59)
    history.append("busy", "E", {})
    assert (await history.since("idle", None)).last_seq > 0
    now += timedelta(seconds=2)
    history.append("busy", "E", {})
    assert list(history._channels) == ["busy"]


def test_non_ascii_auth_token_is_refused() -> None:
    signer = ChannelAuthSigner([b"k" * 32])
    access = Access("ada", 1.5)
    token = signer.sign("1.2", "private-a", access=access)
    assert signer.verify(token, "1.2", "private-a") == access
    for wrong in ("é" * 64, "\ud800", "", token.replace(".ada", ".eve"), token[:64]):
        assert signer.verify(wrong, "1.2", "private-a") is None


async def test_authorizer_that_misses_a_parameter_fails_closed() -> None:
    hub = ChannelHub()
    hub.authorize("team.{team}.{user}", lambda _ws, team="any": True)
    with pytest.raises(TypeError):
        await hub.can_subscribe("team.1.2", object())
    hub.authorize("lost.{team}", lambda _ws, org, team="x": True)
    with pytest.raises(TypeError):
        await hub.can_subscribe("lost.1", object())
    hub.authorize("rest.{org}.{team}", lambda _ws, team, *rest: (team, rest) == ("T", ("O",)))
    assert await hub.can_subscribe("rest.O.T", object()) is True
    hub.authorize("mixed.{org}.{team}", lambda _ws, team, other: (team, other) == ("T", "O"))
    assert await hub.can_subscribe("mixed.O.T", object()) is True
    requester = object()
    hub.authorize("own.{user}", lambda user: user is requester)
    assert await hub.can_subscribe("own.7", requester) is True
    hub.authorize("some.{team}.{room}", lambda *, team: team == "1")
    assert await hub.can_subscribe("some.1.2", requester) is True


async def test_standalone_server_does_not_report_a_client_that_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from karu.reverb import commands
    from karu.web.websocket import WebSocketDisconnect

    reported: list[BaseException] = []

    async def gone(_ws: Any) -> None:
        raise WebSocketDisconnect(1006)

    monkeypatch.setattr(commands, "serve_reverb", gone)
    app = App(_options())
    async with app:

        class _Reporter:
            async def report(self, exc: BaseException, **_context: Any) -> None:
                reported.append(exc)

        monkeypatch.setattr(app, "error_reporter", _Reporter())
        asgi = build_reverb_asgi_app(app)
        session = WebSocketSession(asgi, "/ws", base_url="http://localhost")
        with pytest.raises(WebSocketClosed):
            await session.__aenter__()
    assert reported == []


async def test_broadcast_fake_entered_twice_restores_the_original() -> None:
    async with TestClient(_options()) as client:
        broadcaster = client.app.broadcaster
        fake = fake_broadcast(client)
        with fake:
            with fake:
                pass
            await broadcaster.publish("news", "Tick", {})
        fake.assert_broadcast("Tick", times=1)
        await broadcaster.publish("news", "Tock", {})
        fake.assert_not_broadcast("Tock")


async def test_redis_listener_retries_when_the_client_cannot_be_built() -> None:
    calls = 0

    def client() -> Any:
        nonlocal calls
        calls += 1
        raise ValueError("bad redis url")

    driver = RedisDriver(client, ChannelHub(), reconnect_delay=0, presence=False)
    driver.start_soon()
    while calls < 3:
        await asyncio.sleep(0)
    await driver.stop()
