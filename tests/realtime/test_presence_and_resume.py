"""Regression tests: cluster-wide presence and sequenced history/resume for karu.broadcast."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from karu import App, Options, Routes
from karu._internal.errors import StartupError
from karu.broadcast import BroadcastMessage, LocalDriver, RedisDriver
from karu.config.env import read_testing_env
from karu.reverb import (
    RESUME_FAILED,
    SUBSCRIPTION_SUCCEEDED,
    ChannelHub,
    ChannelMember,
    Connection,
    serve,
    subscribe_and_reply,
    window_from,
)
from karu.routing import Router
from karu.testing import TestClient
from karu.testing.contracts import (
    contract_broadcast_driver,
    contract_broadcast_history,
    contract_broadcast_presence,
)
from karu.testing.services import require_redis
from karu.testing.two_apps import two_apps

ADDED, REMOVED = "karu_internal:member_added", "karu_internal:member_removed"


class _Sock:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.frames.append(payload)

    def events(self, name: str) -> list[Any]:
        return [f.get("data") for f in self.frames if f.get("event") == name]


def _app(extra: dict[str, str] | None = None) -> App:
    return App(Options(env=read_testing_env(extra or {})))


def _redis_env(prefix: str, **extra: str) -> dict[str, str]:
    return {"BROADCAST_DRIVER": "redis", "BROADCAST_PREFIX": prefix, **extra}


async def _until(hubs: list[ChannelHub], predicate: Callable[[], bool], timeout: float = 3) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        for hub in hubs:
            await hub.flush()
        if predicate():
            return True
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(0.01)


@asynccontextmanager
async def _cluster(**extra: str) -> AsyncGenerator[tuple[TestClient, TestClient, str]]:
    prefix = f"kpr_{secrets.token_hex(4)}"
    async with two_apps(env=_redis_env(prefix, **extra), redis_url=require_redis()) as (a, b):
        await a.app.broadcaster.start()
        await b.app.broadcaster.start()
        try:
            yield a, b, prefix
        finally:
            client = a.app.redis.from_()
            keys = [k async for k in client.scan_iter(match=f"{prefix}*")]
            if keys:
                await client.delete(*keys)


def _join(hub: ChannelHub, sock: _Sock) -> Connection:
    conn = hub.connect(sock)
    conn.presence_events = True
    return conn


# -- units ------------------------------------------------------------------------------------
def test_history_window_detects_gaps_and_resets() -> None:
    assert window_from(5, None, []).complete
    assert window_from(5, 5, []).complete
    assert not window_from(5, 9, []).complete  # counter reset / expired history
    frames = [(3, "e", 1), (4, "e", 2), (5, "e", 3)]
    assert window_from(5, 2, frames).frames == frames
    trimmed = window_from(5, 1, frames)
    assert not trimmed.complete and trimmed.frames == []


async def test_connection_hold_buffers_and_release_drops_replayed_seqs() -> None:
    sock = _Sock()
    conn = Connection(sock, outbox_size=4)
    conn.channels["c"] = None
    conn.hold("c")
    for seq in (1, 2, 3):
        assert conn.offer({"channel": "c", "event": "e", "seq": seq}, channel="c")
    conn.offer({"event": "direct"})
    await conn.flush()
    assert [f["event"] for f in sock.frames] == ["direct"]
    conn.release("c", after_seq=2)
    await conn.flush()
    assert [f.get("seq") for f in sock.frames] == [None, 3]
    conn.close()


async def test_presence_and_history_config_is_validated() -> None:
    with pytest.raises(StartupError, match="BROADCAST_PRESENCE_HEARTBEAT"):
        _app({"BROADCAST_PRESENCE_TTL": "5", "BROADCAST_PRESENCE_HEARTBEAT": "5"})
    with pytest.raises(StartupError, match="BROADCAST_HISTORY"):
        _app({"BROADCAST_HISTORY": "-1"})
    app = _app({"BROADCAST_HISTORY": "50", "BROADCAST_PRESENCE_TTL": "1m"})
    assert app.config.broadcast.history == 50
    assert app.config.broadcast.presence_ttl == 60.0
    assert app.reverb.history is not None and app.reverb.presence is None


# -- local driver -------------------------------------------------------------------------------
async def test_local_driver_keeps_per_process_presence_contract() -> None:
    hub = ChannelHub()
    await contract_broadcast_presence([hub])


async def test_local_driver_history_contract_and_unsequenced_default() -> None:
    hub = ChannelHub()
    await contract_broadcast_history(LocalDriver(hub, history=3), hub, size=3)
    plain = ChannelHub()
    await contract_broadcast_driver(LocalDriver(plain), plain)
    sock = _Sock()
    plain.subscribe("room", sock)
    await LocalDriver(plain).publish(BroadcastMessage(("room",), "E", {}))
    await plain.flush()
    assert "seq" not in sock.frames[0]  # history off by default: frames stay unsequenced


async def test_resume_without_history_signals_resume_failed() -> None:
    hub, sock = ChannelHub(), _Sock()
    await subscribe_and_reply(hub, hub.connect(sock), "room", member=None, since_seq=4)
    await hub.flush()
    assert [f["event"] for f in sock.frames] == [SUBSCRIPTION_SUCCEEDED, RESUME_FAILED]
    assert sock.frames[1]["data"] == {"since_seq": 4, "seq": None, "reason": "history_disabled"}


async def test_websocket_protocol_resumes_with_since_seq() -> None:
    def web(router: Router) -> None:
        router.websocket("/ws", lambda ws: serve(ws, authenticate=False))

    opts = Options(env=read_testing_env({"BROADCAST_HISTORY": "10"}), routes=Routes(bare=web))
    async with TestClient(opts) as client:
        async with client.websocket("/ws") as ws:
            await ws.receive_json()
            await ws.send_json({"event": "karu:subscribe", "data": {"channel": "feed"}})
            hello = await ws.receive_json()
            assert hello["event"] == SUBSCRIPTION_SUCCEEDED and hello["data"] == {"seq": 0}
            for n in range(3):
                await client.app.broadcaster.publish("feed", "Post", {"n": n})
            seqs = [(await ws.receive_json())["seq"] for _ in range(3)]
            first = seqs[0]
            assert first > 1 and seqs == [first, first + 1, first + 2]
        await client.app.broadcaster.publish("feed", "Post", {"n": 3})
        async with client.websocket("/ws") as ws:
            await ws.receive_json()
            sub = {"channel": "feed", "since_seq": first + 1}
            await ws.send_json({"event": "karu:subscribe", "data": sub})
            frames = [await ws.receive_json() for _ in range(3)]
            assert frames[0]["data"] == {"seq": first + 3}
            assert [(f["event"], f["seq"], f["data"]) for f in frames[1:]] == [
                ("Post", first + 2, {"n": 2}),
                ("Post", first + 3, {"n": 3}),
            ]
            bad = {"channel": "feed", "since_seq": "x"}
            await ws.send_json({"event": "karu:subscribe", "data": bad})
            assert (await ws.receive_json())["data"] == {"message": "Invalid since_seq."}


# -- redis: multi-node ----------------------------------------------------------------------
async def test_redis_presence_roster_spans_nodes_contract() -> None:
    async with _cluster() as (a, b, _prefix):
        await contract_broadcast_presence([a.app.reverb, b.app.reverb])
        assert await a.app.broadcaster.members("presence-nobody") == []


async def test_redis_presence_reaps_crashed_node_after_ttl() -> None:
    env = {"BROADCAST_PRESENCE_TTL": "30", "BROADCAST_PRESENCE_HEARTBEAT": "10"}
    async with _cluster(**env) as (a, b, prefix):
        channel = "presence-room.7"
        on_a, on_b = _Sock(), _Sock()
        await a.app.reverb.join(channel, _join(a.app.reverb, on_a), ChannelMember("1"))
        await b.app.reverb.join(channel, _join(b.app.reverb, on_b), ChannelMember("2"))
        assert [m.id for m in await a.app.broadcaster.members(channel)] == ["1", "2"]

        driver_b: Any = b.app.broadcaster.driver
        await driver_b.presence.abandon()  # node B "crashes": no leave, no more heartbeats
        b.app.reverb.disconnect(on_b)
        driver_a: Any = a.app.broadcaster.driver
        await driver_a.presence.sweep()
        assert [m.id for m in await a.app.broadcaster.members(channel)] == ["1", "2"]

        a.travel(31)  # past the TTL on node A's clock; A's sweep re-beats its own entries
        await driver_a.presence.sweep()
        assert [m.id for m in await a.app.broadcaster.members(channel)] == ["1"]
        assert await _until([a.app.reverb], lambda: bool(on_a.events(REMOVED)))
        assert on_a.events(REMOVED) == [{"id": "2", "info": {}}]
        # A third node sweeping later finds nothing to reap: exactly one announcement.
        third = _app({"REDIS_URL": require_redis(), **_redis_env(prefix)})
        async with third:
            third.set_clock(a.app.clock)
            third_driver: Any = third.broadcaster.driver
            await third_driver.presence.sweep()
        await asyncio.sleep(0.1)
        await a.app.reverb.flush()
        assert on_a.events(REMOVED) == [{"id": "2", "info": {}}]
        assert [m.id for m in await a.app.broadcaster.members(channel)] == ["1"]


async def test_redis_presence_graceful_shutdown_announces_leave() -> None:
    prefix = f"kpr_{secrets.token_hex(4)}"
    env = {"REDIS_URL": require_redis(), **_redis_env(prefix)}
    node_a, node_b = _app(env), _app(env)
    on_a = _Sock()
    async with node_a:
        await node_a.broadcaster.start()
        async with node_b:
            await node_b.broadcaster.start()
            await node_a.reverb.join("presence-x", _join(node_a.reverb, on_a), ChannelMember("1"))
            await node_b.reverb.join(
                "presence-x", _join(node_b.reverb, _Sock()), ChannelMember("2")
            )
        assert await _until([node_a.reverb], lambda: bool(on_a.events(REMOVED)))
        assert on_a.events(REMOVED) == [{"id": "2", "info": {}}]
        assert [m.id for m in await node_a.broadcaster.members("presence-x")] == ["1"]
        client = node_a.redis.from_()
        node_a.reverb.disconnect(on_a)
        await node_a.reverb.flush()
        assert [k async for k in client.scan_iter(match=f"{prefix}*")] == []


async def test_redis_history_contract_and_gap_free_order_across_nodes() -> None:
    async with _cluster(BROADCAST_HISTORY="4") as (a, b, _prefix):
        await contract_broadcast_driver(a.app.broadcaster.driver, a.app.reverb)
        await contract_broadcast_history(a.app.broadcaster.driver, a.app.reverb, size=4)

        on_a, on_b = _Sock(), _Sock()
        await subscribe_and_reply(a.app.reverb, a.app.reverb.connect(on_a), "ch", member=None)
        await subscribe_and_reply(b.app.reverb, b.app.reverb.connect(on_b), "ch", member=None)

        async def burst(node: TestClient, tag: str) -> None:
            for n in range(25):
                await node.app.broadcaster.publish("ch", "E", {"from": tag, "n": n})

        await asyncio.gather(burst(a, "a"), burst(b, "b"))
        hubs = [a.app.reverb, b.app.reverb]
        assert await _until(hubs, lambda: len(on_a.frames) >= 51 and len(on_b.frames) >= 51)
        seq_a = [f["seq"] for f in on_a.frames if f["event"] == "E"]
        seq_b = [f["seq"] for f in on_b.frames if f["event"] == "E"]
        first = seq_a[0]
        last = first + 49
        assert seq_a == seq_b == list(range(first, last + 1))
        assert [f["data"] for f in on_a.frames[1:]] == [f["data"] for f in on_b.frames[1:]]

        # A client of node A reconnects to node B and resumes from its last seen seq.
        resumed = _Sock()
        conn = b.app.reverb.connect(resumed)
        await subscribe_and_reply(b.app.reverb, conn, "ch", member=None, since_seq=last - 3)
        await b.app.reverb.flush()
        assert [f.get("seq") for f in resumed.frames] == [None, last - 2, last - 1, last]
        assert resumed.frames[0]["data"] == {"seq": last}
        stale = _Sock()
        conn = b.app.reverb.connect(stale)
        await subscribe_and_reply(b.app.reverb, conn, "ch", member=None, since_seq=first + 9)
        await b.app.reverb.flush()
        assert stale.frames[1]["event"] == RESUME_FAILED
        assert stale.frames[1]["data"] == {
            "since_seq": first + 9,
            "seq": last,
            "reason": "history_gap",
        }


async def test_redis_driver_without_history_publishes_plain_frames() -> None:
    app = _app({"REDIS_URL": require_redis()})
    async with app:
        hub = ChannelHub()
        driver = RedisDriver(lambda: app.redis.from_(), hub, channel=f"kpr_{secrets.token_hex(4)}")
        try:
            assert hub.history is None and hub.presence is driver.presence
            await contract_broadcast_driver(driver, hub)
        finally:
            await driver.stop()


async def test_redis_presence_heartbeat_loop_reaps_without_manual_sweep() -> None:
    env = {"BROADCAST_PRESENCE_TTL": "600ms", "BROADCAST_PRESENCE_HEARTBEAT": "100ms"}
    async with _cluster(**env) as (a, b, _prefix):
        on_a = _Sock()
        await a.app.reverb.join("presence-hb", _join(a.app.reverb, on_a), ChannelMember("1"))
        await b.app.reverb.join("presence-hb", _join(b.app.reverb, _Sock()), ChannelMember("2"))
        await asyncio.sleep(0.9)  # several heartbeats: live members must not expire
        assert [m.id for m in await a.app.broadcaster.members("presence-hb")] == ["1", "2"]
        driver_b: Any = b.app.broadcaster.driver
        await driver_b.presence.abandon()
        assert await _until([a.app.reverb], lambda: bool(on_a.events(REMOVED)), timeout=5)
        assert [m.id for m in await a.app.broadcaster.members("presence-hb")] == ["1"]


async def test_websocket_presence_roster_and_events_across_two_nodes() -> None:
    prefix = f"kpr_{secrets.token_hex(4)}"

    def web(router: Router) -> None:
        router.websocket("/ws", lambda ws: serve(ws, authenticate=False))

    def options() -> Options:
        return Options(
            routes=Routes(bare=web),
            register=lambda r: r.channel(
                "presence-room.{id}", lambda ws, id: {"id": ws.query_params["u"], "info": {}}
            ),
        )

    async def subscribe(ws: Any) -> dict[str, Any]:
        await ws.receive_json()
        await ws.send_json({"event": "karu:subscribe", "data": {"channel": "presence-room.1"}})
        return await ws.receive_json()

    env = _redis_env(prefix)
    async with two_apps(options, env=env, redis_url=require_redis()) as (a, b):
        async with a.websocket("/ws?u=ada") as ws_a, b.websocket("/ws?u=linus") as ws_b:
            first = await subscribe(ws_a)
            assert first["data"]["presence"]["ids"] == ["ada"]
            second = await subscribe(ws_b)
            assert second["data"]["presence"]["ids"] == ["ada", "linus"]
            added = await ws_a.receive_json()
            assert (added["event"], added["data"]["id"]) == (ADDED, "linus")
        assert await _until([a.app.reverb, b.app.reverb], lambda: True)
        assert await a.app.broadcaster.members("presence-room.1") == []
        async with a.websocket("/ws?u=ada") as ws_a:
            await subscribe(ws_a)
            async with b.websocket("/ws?u=linus") as ws_b:
                await subscribe(ws_b)
                assert (await ws_a.receive_json())["event"] == ADDED
            removed = await ws_a.receive_json()
            assert (removed["event"], removed["data"]["id"]) == (REMOVED, "linus")
        assert await _until([a.app.reverb, b.app.reverb], lambda: True)
        client = a.app.redis.from_()
        assert [k async for k in client.scan_iter(match=f"{prefix}*")] == []


async def test_presence_settle_is_bounded_and_never_spins() -> None:
    """settle() waits for work scheduled before the call, never chases or spins.

    Regression: settle() looped ``while self._pending: gather(...)``; a finished task left
    in the set (or a stream of newly scheduled heartbeat work) made it spin forever at
    full CPU, hanging the suite under xdist.
    """
    from datetime import UTC, datetime

    from karu.broadcast.presence import RedisPresence

    async def _publish(_msg: Any) -> None:
        return None

    presence = RedisPresence(
        lambda: None, _publish, prefix="p", node_id="n", clock=lambda: datetime.now(UTC)
    )
    finished = asyncio.get_running_loop().create_task(asyncio.sleep(0))
    await finished
    presence._pending.add(finished)  # a finished task whose done-callback never pruned it
    await asyncio.wait_for(presence.settle(), timeout=1)
    assert finished not in presence._pending

    stop = asyncio.Event()

    async def _keep_scheduling() -> None:  # heartbeat-like: work keeps arriving
        n = 0
        while not stop.is_set():
            presence._schedule(("c", f"s{n % 3}"), lambda: asyncio.sleep(0.001))
            n += 1
            await asyncio.sleep(0.0005)

    feeder = asyncio.get_running_loop().create_task(_keep_scheduling())
    try:
        await asyncio.sleep(0.01)
        await asyncio.wait_for(presence.settle(), timeout=1)
        await asyncio.wait_for(presence.settle(("c", "s1")), timeout=1)
    finally:
        stop.set()
        await feeder
        await presence.settle()
