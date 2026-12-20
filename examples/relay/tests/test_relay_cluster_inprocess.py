"""Two/three App instances in one process sharing a MemoryBroker: the full WS stack."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from relay_testkit import AsgiWs, WsClosedError, make_app

from karu import App
from karu.testing import TestClient
from relay.bridge import Bridge, MemoryBroker


@dataclass
class Cluster:
    apps: list[App]
    clients: list[TestClient]
    tokens: dict[str, str]
    broker: MemoryBroker

    def bridge(self, i: int) -> Bridge:
        return self.apps[i].services_of(Bridge)

    async def ws(self, i: int, user: str) -> AsgiWs:
        c = AsgiWs(self.apps[i], "/ws", f"token={self.tokens[user]}")
        await c.connect()
        return c


async def _make_user(client: TestClient, name: str, room: str) -> str:
    res = await client.command().run("relay:user", name, f"{name}@example.com", f"--room={room}")
    res.assert_success()
    return res.output.split()[1]


@pytest.fixture
async def cluster(tmp_path: Path) -> AsyncIterator[Cluster]:
    broker = MemoryBroker()
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'relay.db'}"
    apps = [
        make_app({"RELAY_NODE_ID": f"node-{n}", "DB_URL": db_url}, services=(broker,))
        for n in "abc"
    ]
    async with AsyncExitStack() as stack:
        clients = [await stack.enter_async_context(TestClient(a)) for a in apps]
        async with apps[0].scope():
            await apps[0].migrator().run()
        tokens = {n: await _make_user(clients[0], n, "lobby") for n in ("alice", "bob", "carol")}
        tokens["mallory"] = await _make_user(clients[0], "mallory", "elsewhere")
        yield Cluster(apps, clients, tokens, broker)


async def _sub(ws: AsgiWs, channel: str, **extra: Any) -> dict[str, Any]:
    return await ws.call({"action": "subscribe", "channel": channel, **extra})


async def test_cross_node_delivery_ordering_presence_and_exclude(cluster: Cluster) -> None:
    a = await cluster.ws(0, "alice")
    b = await cluster.ws(1, "bob")
    c = await cluster.ws(2, "carol")
    try:
        sub_a = await _sub(a, "presence-room.lobby")
        assert sub_a["event"] == "subscribed"
        await _sub(b, "presence-room.lobby")
        joined = await a.expect(lambda f: f["event"] == "presence.joined")
        assert joined["data"]["id"] and joined["node"] == "node-b"
        sub_c = await _sub(c, "presence-room.lobby")
        assert {m["info"]["name"] for m in sub_c["data"]["members"]} == {"alice", "bob", "carol"}

        for i in range(20):
            await a.send({"action": "send", "channel": "presence-room.lobby", "body": f"m{i}"})
        got = []
        while len(got) < 20:
            f = await c.expect(lambda f: f["event"] == "message")
            got.append(f)
        assert [f["data"]["body"] for f in got] == [f"m{i}" for i in range(20)]
        seqs = [f["seq"] for f in got]
        assert seqs == sorted(seqs) and seqs[-1] - seqs[0] == 19
        assert {f["node"] for f in got} == {"node-a"}

        # whisper excludes the sender's own connection but reaches other nodes
        await b.send({"action": "whisper", "channel": "presence-room.lobby", "event": "typing"})
        typing = await c.expect(lambda f: f["event"] == "client-typing")
        assert typing["node"] == "node-b"
        await a.expect(lambda f: f["event"] == "client-typing")
        b.frames.clear()
        await b.call({"action": "ping"}, "pong")
        assert not [f for f in b.frames if f["event"] == "client-typing"]

        await b.close()
        left = await a.expect(lambda f: f["event"] == "presence.left")
        assert left["node"] == "node-b"
    finally:
        await a.close()
        await c.close()


async def test_channel_authorization_fails_closed(cluster: Cluster) -> None:
    m = await cluster.ws(0, "mallory")
    try:
        denied = await _sub(m, "presence-room.lobby")
        assert denied["event"] == "subscription_error"
        assert (await _sub(m, "private-user.1"))["event"] == "subscription_error"
        assert (await _sub(m, "private-unknown"))["event"] == "subscription_error"
        assert (await _sub(m, "public.news"))["event"] == "subscribed"
        sent = await m.call({"action": "send", "channel": "presence-room.lobby", "body": "x"})
        assert sent["data"]["error"] == "not subscribed"
    finally:
        await m.close()
    with pytest.raises(WsClosedError) as info:
        await AsgiWs(cluster.apps[0], "/ws", "token=nope").connect()
    assert info.value.code == 4401


async def test_private_user_notifications_reach_any_node(cluster: Cluster) -> None:
    bob = await cluster.ws(2, "bob")
    try:
        bob_id = await _user_id(cluster, "bob")
        assert (await _sub(bob, f"private-user.{bob_id}"))["event"] == "subscribed"
        res = await cluster.clients[1].post_json(
            f"/api/users/{bob_id}/notify", {"title": "ping"}, headers=_auth(cluster, "alice")
        )
        res.assert_ok()
        note = await bob.expect(lambda f: f["event"] == "notification")
        assert note["data"] == {"title": "ping", "from": "alice"} and note["node"] == "node-b"
    finally:
        await bob.close()


async def test_resume_from_last_seq_after_reconnect_to_other_node(cluster: Cluster) -> None:
    a = await cluster.ws(0, "alice")
    b = await cluster.ws(1, "bob")
    await _sub(a, "presence-room.lobby")
    await _sub(b, "presence-room.lobby")
    for i in range(3):
        await a.call(
            {"action": "send", "channel": "presence-room.lobby", "body": f"pre{i}"}, "sent"
        )
    last = (await b.expect(lambda f: f["event"] == "message" and f["data"]["body"] == "pre2"))[
        "seq"
    ]
    await b.close()  # "node b dies" for this client
    for i in range(5):
        await a.call(
            {"action": "send", "channel": "presence-room.lobby", "body": f"gap{i}"}, "sent"
        )
    b2 = await cluster.ws(2, "bob")  # reconnect elsewhere and resume
    try:
        sub = await _sub(b2, "presence-room.lobby", last_seq=last)
        assert sub["data"]["replayed"] >= 5 and sub["data"]["gap"] is False
        await a.send({"action": "send", "channel": "presence-room.lobby", "body": "live"})
        # Replayed frames are queued before the "subscribed" ack, so read the frame log.
        await b2.expect(lambda f: f["event"] == "message" and f["data"]["body"] == "live")
        bodies = [f["data"]["body"] for f in b2.frames if f["event"] == "message"]
        assert bodies == [*(f"gap{i}" for i in range(5)), "live"]
        seqs = [f["seq"] for f in b2.frames if f.get("seq") and f["seq"] > last]
        assert seqs == sorted(set(seqs))  # no duplicates, strictly increasing
    finally:
        await a.close()
        await b2.close()


async def test_presence_expires_when_node_stops_heartbeating(cluster: Cluster) -> None:
    a = await cluster.ws(0, "alice")
    b = await cluster.ws(1, "bob")
    try:
        await _sub(a, "presence-room.lobby")
        await _sub(b, "presence-room.lobby")
        await a.expect(lambda f: f["event"] == "presence.joined")
        # Simulate node-b dying: its supervisor tick stops, so its entries go stale.
        await cluster.apps[1].stop_ticks()
        for client in cluster.clients:
            client.travel(timedelta(seconds=30))
        left = await a.expect(lambda f: f["event"] == "presence.left", timeout=5)
        assert left["node"] in {"node-a", "node-c"}  # announced by a surviving reaper
        assert [m["info"]["name"] for m in await _members(cluster)] == ["alice"]
    finally:
        await a.close()
        await b.close()


async def _members(cluster: Cluster) -> list[dict[str, Any]]:
    async with cluster.apps[0].scope():
        return await cluster.bridge(0).members("presence-room.lobby")


async def _user_id(cluster: Cluster, name: str) -> int:
    from karu import model
    from relay.models import User

    async with cluster.apps[0].scope():
        user = await model.query(User).where("name", name).first()
    assert user is not None and user.id is not None
    return user.id


def _auth(cluster: Cluster, name: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {cluster.tokens[name]}"}


async def test_listener_restarts_after_failure(cluster: Cluster) -> None:
    bridge = cluster.bridge(0)
    async with cluster.apps[0].scope():
        await bridge.ensure_started()
    starts = bridge.stats["listener_starts"]
    cluster.broker.subscribers.clear()  # orphan the listener queue -> deliveries stop
    for task in list(cluster.apps[0]._background._tasks):
        task.cancel()
    await asyncio.sleep(0.3)
    assert bridge.stats["listener_starts"] > starts  # the supervisor Tick revived it
