"""Redis transport: Lua-atomic INCR + XADD + PUBLISH, PSUBSCRIBE fan-in, ZSET presence/nodes.

Every key and pub/sub channel is prefixed (default ``relay:``). Pub/sub channels are
global across Redis logical DBs, so the prefix is what isolates us from other apps.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from relay.bridge.transport import Frame, PresenceEntry

__all__ = ["PUBLISH_LUA", "RedisTransport"]

# KEYS: seq counter, history stream. ARGV: pubsub channel, blob, history maxlen.
# Running INCR + XADD + PUBLISH in one script makes Redis' single-threaded execution
# order *the* per-channel order: seq N is always published before seq N+1.
PUBLISH_LUA = """
local seq = redis.call('INCR', KEYS[1])
local msg = seq .. '|' .. ARGV[2]
redis.call('XADD', KEYS[2], 'MAXLEN', '~', ARGV[3], seq .. '-0', 'b', ARGV[2])
redis.call('PUBLISH', ARGV[1], msg)
return seq
"""


def _s(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


class RedisTransport:
    def __init__(self, client: Any, *, prefix: str = "relay:", history_max: int = 1000) -> None:
        self._r = client
        self._p = prefix
        self._history_max = history_max
        self._publish = client.register_script(PUBLISH_LUA)
        self._pubsubs: list[Any] = []

    def _k(self, *parts: str) -> str:
        return self._p + ":".join(parts)

    async def publish(self, channel: str, blob: str) -> int:
        keys = [self._k("seq", channel), self._k("hist", channel)]
        args = [self._k("ch", channel), blob, str(self._history_max)]
        return int(await self._publish(keys=keys, args=args))

    async def listen(self, stop: asyncio.Event) -> AsyncIterator[Frame]:
        pubsub = self._r.pubsub()
        self._pubsubs.append(pubsub)
        prefix = self._k("ch", "")
        await pubsub.psubscribe(prefix + "*")
        try:
            while not stop.is_set():
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.25)
                if msg is None or msg.get("type") != "pmessage":
                    continue
                channel = _s(msg["channel"])[len(prefix) :]
                seq_raw, _, blob = _s(msg["data"]).partition("|")
                yield channel, int(seq_raw), blob
        finally:
            if pubsub in self._pubsubs:
                self._pubsubs.remove(pubsub)
            await pubsub.aclose()

    async def history(self, channel: str, after_seq: int, limit: int) -> list[tuple[int, str]]:
        rows = await self._r.xrange(self._k("hist", channel), f"{after_seq + 1}-0", "+", limit)
        out: list[tuple[int, str]] = []
        for entry_id, fields in rows:
            seq = int(_s(entry_id).split("-", 1)[0])
            out.append((seq, _s(fields.get(b"b", fields.get("b", b"")))))
        return out

    async def last_seq(self, channel: str) -> int:
        raw = await self._r.get(self._k("seq", channel))
        return int(raw) if raw is not None else 0

    async def presence_add(self, channel: str, conn_key: str, member: str, ts: float) -> None:
        async with self._r.pipeline(transaction=True) as pipe:
            pipe.zadd(self._k("presence", channel), {conn_key: ts})
            pipe.hset(self._k("pinfo", channel), conn_key, member)
            pipe.sadd(self._k("presence-index"), channel)
            await pipe.execute()

    async def presence_touch(self, keys: list[tuple[str, str]], ts: float) -> None:
        if not keys:
            return
        async with self._r.pipeline(transaction=False) as pipe:
            for channel, conn_key in keys:
                pipe.zadd(self._k("presence", channel), {conn_key: ts}, xx=True)
            await pipe.execute()

    async def presence_remove(self, channel: str, conn_key: str) -> bool:
        removed = int(await self._r.zrem(self._k("presence", channel), conn_key))
        if removed:
            await self._r.hdel(self._k("pinfo", channel), conn_key)
            if int(await self._r.zcard(self._k("presence", channel))) == 0:
                await self._r.srem(self._k("presence-index"), channel)
        return removed == 1

    async def presence_entries(self, channel: str) -> list[PresenceEntry]:
        scored = await self._r.zrange(self._k("presence", channel), 0, -1, withscores=True)
        if not scored:
            return []
        info = await self._r.hgetall(self._k("pinfo", channel))
        infos = {_s(k): _s(v) for k, v in info.items()}
        return [(_s(k), infos.get(_s(k), "{}"), float(ts)) for k, ts in scored]

    async def presence_channels(self) -> list[str]:
        return sorted(_s(c) for c in await self._r.smembers(self._k("presence-index")))

    async def node_heartbeat(self, node_id: str, info: str, ts: float, ttl: float) -> None:
        async with self._r.pipeline(transaction=True) as pipe:
            pipe.zadd(self._k("nodes"), {node_id: ts})
            pipe.set(self._k("node", node_id), info, px=max(1, int(ttl * 1000)))
            await pipe.execute()

    async def node_remove(self, node_id: str) -> None:
        await self._r.zrem(self._k("nodes"), node_id)
        await self._r.delete(self._k("node", node_id))

    async def nodes(self, now: float, ttl: float) -> list[tuple[str, str, float]]:
        await self._r.zremrangebyscore(self._k("nodes"), "-inf", now - ttl)
        scored = await self._r.zrange(self._k("nodes"), 0, -1, withscores=True)
        if not scored:
            return []
        ids = [_s(n) for n, _ in scored]
        infos = await self._r.mget([self._k("node", n) for n in ids])
        return [
            (n, _s(info), float(ts))
            for (n, (_raw, ts), info) in zip(ids, scored, infos, strict=True)
            if info is not None
        ]

    async def close(self) -> None:
        for pubsub in list(self._pubsubs):
            await pubsub.aclose()
        self._pubsubs.clear()
