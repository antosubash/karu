"""Unit tier: outbox backpressure, wire codec crypto, transport contract (memory + Redis)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from relay_testkit import APP_KEY, REDIS_URL, redis_available

from karu.crypt import Encrypter, generate_key
from karu.reverb import ChannelHub
from relay.bridge import Connection, Envelope, MemoryBroker, MemoryTransport, WireCodec, WireError
from relay.bridge.contracts import contract_bridge_transport
from relay.bridge.outbox import SlowConsumerError


class StuckSocket:
    """A consumer whose network send never completes (full TCP window)."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.sent: list[Any] = []

    async def send_json(self, data: Any) -> None:
        await self.release.wait()
        self.sent.append(data)


class FastSocket:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send_json(self, data: Any) -> None:
        self.sent.append(data)


async def test_finding_channelhub_broadcast_is_head_of_line_blocked_by_slow_socket() -> None:
    """FINDINGS #3 repro: one stuck subscriber stalls broadcast for everyone."""
    hub = ChannelHub()
    stuck, fast = StuckSocket(), FastSocket()
    hub.subscribe("room", stuck)
    hub.subscribe("room", fast)
    task = asyncio.create_task(hub.broadcast("room", "e", 1))
    await asyncio.sleep(0.1)
    assert not task.done() and fast.sent == []  # fast socket starved behind the stuck one
    stuck.release.set()
    assert await task == 2


async def test_outbox_isolates_slow_consumer_and_drops_it_when_full() -> None:
    hub = ChannelHub()
    dropped: list[Connection] = []
    slow = Connection(StuckSocket(), conn_id="slow", outbox_size=8, on_drop=dropped.append)
    fast_ws = FastSocket()
    fast = Connection(fast_ws, conn_id="fast", outbox_size=8)
    for c in (slow, fast):
        c.start()
        hub.subscribe("room", c)
    started = time.perf_counter()
    for i in range(1, 51):
        env = Envelope(channel="room", event="msg", data=i, node="n", seq=i)
        await hub.broadcast("room", "msg", env)
        await asyncio.sleep(0)  # let fast writer drain
    elapsed = time.perf_counter() - started
    assert elapsed < 0.5  # never blocked on the stuck socket
    assert dropped == [slow] and slow.dropped
    assert hub.connection_count("room") == 1  # hub pruned it because send_json raised
    assert [f["seq"] for f in fast_ws.sent] == list(range(1, 51))
    with pytest.raises(SlowConsumerError):
        slow.offer({"event": "x"})
    await slow.aclose()
    await fast.aclose()


async def test_outbox_dedupes_and_orders_resume_buffer() -> None:
    ws = FastSocket()
    conn = Connection(ws, conn_id="c", outbox_size=100)
    conn.begin_resume("room", 3)
    conn.offer({"channel": "room", "seq": 7, "event": "m"})  # live, buffered
    conn.offer({"channel": "room", "seq": 2, "event": "m"})  # older than resume point: dropped
    replay = [{"channel": "room", "seq": s, "event": "m"} for s in (4, 5, 6, 7)]
    assert conn.finish_resume("room", replay) == 4
    conn.offer({"channel": "room", "seq": 6, "event": "m"})  # late duplicate
    conn.start()
    await asyncio.sleep(0.05)
    assert [f["seq"] for f in ws.sent] == [4, 5, 6, 7]
    await conn.aclose()


def test_wire_codec_binds_ciphertext_to_channel_and_fails_closed() -> None:
    enc = Encrypter(APP_KEY)
    codec = WireCodec(enc)
    env = Envelope(channel="presence-room.a", event="message", data={"b": "secret"}, node="n1")
    blob = codec.encode(env)
    assert blob.startswith("e") and "secret" not in blob
    assert codec.decode("presence-room.a", 9, blob).data == {"b": "secret"}
    with pytest.raises(WireError):  # replayed onto another channel -> AAD mismatch
        codec.decode("presence-room.b", 9, blob)
    with pytest.raises(WireError):  # different cluster key
        WireCodec(Encrypter(generate_key())).decode("presence-room.a", 9, blob)
    plain = WireCodec(None).encode(env)
    with pytest.raises(WireError):  # sealing node refuses injected plaintext
        codec.decode("presence-room.a", 9, plain)
    assert WireCodec(None).decode("presence-room.a", 1, plain).event == "message"


async def test_transport_contract_memory() -> None:
    broker = MemoryBroker()
    await contract_bridge_transport(lambda: MemoryTransport(broker))


@pytest.mark.skipif(not redis_available(), reason="Redis not reachable")
async def test_transport_contract_redis() -> None:
    import redis.asyncio as aioredis

    from karu import str as karu_str
    from relay.bridge.redis_transport import RedisTransport

    prefix = f"relay-t{karu_str.random(6).lower()}:"
    clients: list[Any] = []

    def make() -> RedisTransport:
        client = aioredis.from_url(REDIS_URL)
        clients.append(client)
        return RedisTransport(client, prefix=prefix)

    try:
        await contract_bridge_transport(make)
    finally:
        keys = await clients[0].keys(prefix + "*")
        if keys:
            await clients[0].delete(*keys)
        for c in clients:
            await c.aclose()
