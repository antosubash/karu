"""Integration tier: 3 real uvicorn nodes + Redis + Postgres, real ``websockets`` clients.

Run: ``uv run pytest examples/relay/tests -m integration -s`` (``-s`` shows latency numbers).
"""

from __future__ import annotations

import asyncio
import json
import socket
import statistics
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import websockets
from relay_cluster import Cluster, run_cli
from relay_testkit import postgres_available, redis_available

from karu import str as karu_str

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (redis_available() and postgres_available()), reason="Redis/Postgres not reachable"
    ),
]

ROOM = "presence-room.lobby"
REPORT: dict[str, Any] = {}


@pytest.fixture(scope="module")
def cluster(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Cluster, dict[str, str]]]:
    prefix = f"relay-it{karu_str.random(6).lower()}:"
    c = Cluster(prefix=prefix, logdir=tmp_path_factory.mktemp("relay-logs"))
    run_cli(c.env, "migrate:fresh", "--force")
    tokens = {}
    for name in ("alice", "bob", "carol", "dave"):
        out = run_cli(c.env, "relay:user", name, f"{name}@example.com", "--room=lobby")
        tokens[name] = out.split()[1]
    try:
        for i in (1, 2, 3):
            c.start_node(i)
        yield c, tokens
    finally:
        c.stop_all()
        asyncio.run(_cleanup_redis(prefix))
        if REPORT:
            print("\nRELAY INTEGRATION REPORT:", json.dumps(REPORT, indent=2))


async def _cleanup_redis(prefix: str) -> None:
    import redis.asyncio as aioredis
    from relay_testkit import REDIS_URL

    client = aioredis.from_url(REDIS_URL)
    try:
        for pattern in (prefix + "*", "karu_q:*", "karu_cache*"):
            keys = await client.keys(pattern)
            if keys:
                await client.delete(*keys)
    finally:
        await client.aclose()


class Client:
    def __init__(self, port: int, token: str, **kw: Any) -> None:
        self.url = f"ws://127.0.0.1:{port}/ws?token={token}"
        self.kw = kw
        self.ws: Any = None
        self.frames: list[dict[str, Any]] = []
        self.welcome: dict[str, Any] = {}

    async def __aenter__(self) -> Client:
        if self.kw.pop("tiny_rcvbuf", False):
            # Make a genuinely slow reader: tiny kernel receive buffer + paused reads.
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            sock.connect(("127.0.0.1", int(self.url.split(":")[2].split("/")[0])))
            self.kw["sock"] = sock
        self.ws = await websockets.connect(self.url, **self.kw)
        self.welcome = await self.recv()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.ws.close()

    async def send(self, obj: dict[str, Any]) -> None:
        await self.ws.send(json.dumps(obj))

    async def recv(self, timeout: float = 10) -> dict[str, Any]:
        frame = json.loads(await asyncio.wait_for(self.ws.recv(), timeout))
        frame["_at"] = time.perf_counter()
        frame["_wall"] = time.time()
        self.frames.append(frame)
        return frame

    async def expect(self, pred: Any, timeout: float = 10) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            frame = await self.recv(max(0.05, deadline - time.monotonic()))
            if pred(frame):
                return frame

    async def subscribe(self, channel: str = ROOM, **kw: Any) -> dict[str, Any]:
        await self.send({"action": "subscribe", "channel": channel, "ref": "sub", **kw})
        return await self.expect(lambda f: f.get("ref") == "sub")


def _messages(c: Client) -> list[dict[str, Any]]:
    return [f for f in c.frames if f.get("event") == "message"]


async def test_cross_node_fanout_order_presence_and_latency(cluster: Any) -> None:
    c, tok = cluster
    assert c.nodes() == ["node-1", "node-2", "node-3"]
    async with (
        Client(8501, tok["alice"]) as a,
        Client(8502, tok["bob"]) as b,
        Client(8503, tok["carol"]) as cc,
    ):
        assert {a.welcome["data"]["node"], b.welcome["data"]["node"]} == {"node-1", "node-2"}
        await a.subscribe()
        await b.subscribe()
        joined = await a.expect(lambda f: f["event"] == "presence.joined")
        assert joined["node"] == "node-2"
        sub = await cc.subscribe()
        assert {m["info"]["name"] for m in sub["data"]["members"]} == {"alice", "bob", "carol"}

        n = 300
        sent_at: dict[str, float] = {}

        async def drain(client: Client) -> None:  # read concurrently so timestamps are honest
            while len(_messages(client)) < n:
                await client.recv()

        readers = [asyncio.create_task(drain(x)) for x in (a, b, cc)]
        for i in range(n):
            sent_at[f"m{i}"] = time.perf_counter()
            await a.send({"action": "send", "channel": ROOM, "body": f"m{i}"})
        await asyncio.wait_for(asyncio.gather(*readers), 60)
        for client in (a, b, cc):
            msgs = _messages(client)
            assert [m["data"]["body"] for m in msgs] == [f"m{i}" for i in range(n)]
            seqs = [m["seq"] for m in msgs]
            assert seqs == list(range(seqs[0], seqs[0] + n)), "gap or reorder"
        lat = {
            name: sorted((m["_at"] - sent_at[m["data"]["body"]]) * 1000 for m in _messages(cl))
            for name, cl in (("same_node", a), ("node2", b), ("node3", cc))
        }
        # Pure bridge fan-out: publish() stamps wall-clock ts; all processes share the host clock.
        for name, cl in (("same_node", a), ("node2", b), ("node3", cc)):
            fan = sorted((m["_wall"] - m["ts"]) * 1000 for m in _messages(cl))
            REPORT[f"fanout_ms_{name}"] = {
                "p50": round(statistics.median(fan), 2),
                "p95": round(fan[int(len(fan) * 0.95)], 2),
            }
        REPORT["fanout_messages"] = n
        for name, values in lat.items():
            REPORT[f"latency_ms_{name}"] = {
                "p50": round(statistics.median(values), 2),
                "p95": round(values[int(len(values) * 0.95)], 2),
                "max": round(values[-1], 2),
            }
        # Single-message round trip (no backlog): ping-pong publish
        rtts = []
        for i in range(30):
            t0 = time.perf_counter()
            await a.send({"action": "send", "channel": ROOM, "body": f"rtt{i}"})
            await cc.expect(lambda f, i=i: f.get("data", {}).get("body") == f"rtt{i}")
            rtts.append((time.perf_counter() - t0) * 1000)
        REPORT["latency_ms_cross_node_unloaded_p50"] = round(statistics.median(rtts), 2)
        stats = c.http(3, "GET", "/api/bridge/stats")
        assert stats["listening"] and stats["stats"].get("rejected_frames", 0) == 0


async def test_http_publish_and_private_notification_cross_node(cluster: Any) -> None:
    c, tok = cluster
    me = c.http(1, "POST", "/api/rooms/lobby/join", tok["dave"])
    assert me["joined"] is False
    async with Client(8503, tok["dave"]) as d:
        uid = d.welcome["data"]
        await d.subscribe()
        dave_id = next(
            m["id"] for m in (await d.subscribe())["data"]["members"] if m["info"]["name"] == "dave"
        )
        assert uid  # welcome includes an inspiring quote + node id
        assert (await d.subscribe(f"private-user.{dave_id}"))["event"] == "subscribed"
        c.http(1, "POST", f"/api/users/{dave_id}/notify", tok["alice"], json={"title": "hi"})
        note = await d.expect(lambda f: f["event"] == "notification")
        assert note["node"] == "node-1" and note["data"]["from"] == "alice"
        res = c.http(2, "POST", "/api/rooms/lobby/messages", tok["bob"], json={"body": "via http"})
        msg = await d.expect(lambda f: f["event"] == "message" and f["data"]["body"] == "via http")
        assert msg["seq"] == res["seq"]
        presence = c.http(1, "GET", "/api/rooms/lobby/presence", tok["alice"])
        assert "dave" in {m["info"]["name"] for m in presence["members"]}


async def test_slow_consumer_is_dropped_without_stalling_others(cluster: Any) -> None:
    c, tok = cluster
    big = "x" * 16_000
    async with (
        Client(
            8502, tok["dave"], max_queue=1, max_size=None, tiny_rcvbuf=True, compression=None
        ) as slow,
        Client(8502, tok["carol"], max_size=None) as fast,
        Client(8501, tok["alice"]) as a,
    ):
        await slow.subscribe()
        await fast.subscribe()
        await a.subscribe()
        before = c.http(2, "GET", "/api/bridge/stats")["stats"].get("dropped_consumers", 0)
        # `slow` stops reading; its TCP window fills, then node-2's outbox (64) overflows.
        n = 800
        t0 = time.perf_counter()
        for i in range(n):
            await a.send({"action": "send", "channel": ROOM, "body": f"bp{i}:{big}"})
        while sum(1 for m in _messages(fast) if m["data"]["body"].startswith("bp")) < n:
            await fast.recv(timeout=20)
        REPORT["backpressure_fast_consumer_800x16KB_s"] = round(time.perf_counter() - t0, 2)
        stats = c.http(2, "GET", "/api/bridge/stats")["stats"]
        assert stats.get("dropped_consumers", 0) == before + 1
        with pytest.raises(websockets.ConnectionClosed) as info:
            while True:
                await slow.recv(timeout=10)
        REPORT["slow_consumer_close_code"] = info.value.rcvd.code if info.value.rcvd else None
        assert info.value.rcvd is not None and info.value.rcvd.code == 4008


async def test_node_death_presence_expiry_and_resume_on_another_node(cluster: Any) -> None:
    c, tok = cluster
    async with Client(8501, tok["alice"]) as a:
        await a.subscribe()
        b = Client(8502, tok["bob"])
        await b.__aenter__()
        await b.subscribe()
        await a.send({"action": "send", "channel": ROOM, "body": "before-crash"})
        last = (await b.expect(lambda f: f.get("data", {}).get("body") == "before-crash"))["seq"]

        killed_at = time.perf_counter()
        c.kill("node-2")  # SIGKILL: no shutdown hook, presence must expire by TTL
        for i in range(20):
            await a.send({"action": "send", "channel": ROOM, "body": f"during{i}"})
        left = await a.expect(
            lambda f: f["event"] == "presence.left" and f["data"]["id"], timeout=15
        )
        REPORT["presence_expiry_after_kill_s"] = round(time.perf_counter() - killed_at, 2)
        assert left["node"] in {"node-1", "node-3"}
        assert c.nodes() == ["node-1", "node-3"]

        async with Client(8503, tok["bob"]) as b2:  # client failover + resume
            sub = await b2.subscribe(last_seq=last)
            assert sub["data"]["gap"] is False and sub["data"]["replayed"] >= 20
            bodies = [m["data"]["body"] for m in _messages(b2)]
            assert [x for x in bodies if x.startswith("during")] == [
                f"during{i}" for i in range(20)
            ]
            seqs = [m["seq"] for m in _messages(b2)]
            assert seqs == sorted(set(seqs)) and seqs[0] == last + 1

        c.start_node(2)  # recovery
        await asyncio.sleep(1.5)
        assert c.nodes() == ["node-1", "node-2", "node-3"]
        async with Client(8502, tok["bob"]) as b3:
            await b3.subscribe()
            await a.send({"action": "send", "channel": ROOM, "body": "after-recovery"})
            await b3.expect(lambda f: f.get("data", {}).get("body") == "after-recovery")


async def test_outbound_webhook_worker_delivers_signed_request(
    cluster: Any, tmp_path: Path
) -> None:
    import hashlib
    import hmac

    import uvicorn

    c, tok = cluster
    received: list[tuple[dict[str, str], bytes]] = []

    async def receiver(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        received.append(({k.decode(): v.decode() for k, v in scope["headers"]}, body))
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    server = uvicorn.Server(
        uvicorn.Config(receiver, host="127.0.0.1", port=8508, log_level="error", lifespan="off")
    )
    task = asyncio.create_task(server.serve())
    c.spawn("worker", ["queue:work", "--queue=webhooks", "--concurrency=2"])
    try:
        while not server.started:
            await asyncio.sleep(0.05)
        hook = c.http(
            1,
            "POST",
            "/api/rooms/lobby/webhooks",
            tok["alice"],
            json={"url": "http://127.0.0.1:8508/hook"},
        )
        c.http(
            3, "POST", "/api/rooms/lobby/messages", tok["carol"], json={"body": "to the outside"}
        )
        deadline = time.monotonic() + 20
        while not received and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        assert received, c.log("worker")
        headers, body = received[0]
        mac = hmac.new(
            hook["secret"].encode(),
            headers["x-relay-timestamp"].encode() + b"." + body,
            hashlib.sha256,
        )
        assert headers["x-relay-signature"] == "sha256=" + mac.hexdigest()
        assert json.loads(body)["data"]["body"] == "to the outside"
    finally:
        c.kill("worker")
        server.should_exit = True
        await asyncio.wait_for(task, 10)
