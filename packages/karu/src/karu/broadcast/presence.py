"""Cluster-wide presence in Redis: per-socket entries with heartbeat scores and TTL reaping.

Each subscribed socket owns one entry ``<node>/<socket_id>`` per presence channel in a ZSET
scored by its last heartbeat (the App clock, so ``TestClient.travel`` drives expiry). A
per-channel counter of live entries per member id dedupes several sockets/tabs/nodes of one
user: ``member_added`` is published when a member's first entry appears and
``member_removed`` when its last one goes, on graceful leave or when any live node's sweep
reaps entries older than the TTL (a crashed node). Joins and removals are Lua scripts, so
exactly one node announces each change.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu.broadcast.contracts import BroadcastMessage
from karu.reverb import ChannelMember

__all__ = ["MEMBER_ADDED", "MEMBER_REMOVED", "RedisPresence"]

_logger = logging.getLogger("karu.broadcast")
MEMBER_ADDED = "karu_internal:member_added"
MEMBER_REMOVED = "karu_internal:member_removed"

# KEYS: zset, info, owner, count, index.  ARGV: entry, score, member json, member id, channel.
_JOIN_LUA = """
redis.call('ZADD', KEYS[1], ARGV[2], ARGV[1])
redis.call('HSET', KEYS[2], ARGV[1], ARGV[3])
redis.call('SADD', KEYS[5], ARGV[5])
if redis.call('HSETNX', KEYS[3], ARGV[1], ARGV[4]) == 0 then return 0 end
if redis.call('HINCRBY', KEYS[4], ARGV[4], 1) == 1 then return 1 end
return 0
"""

# KEYS: as above.  ARGV: mode ('entry' | 'stale'), entry or cutoff score, channel.
# Returns the member JSON of every member whose last entry was removed.
_REMOVE_LUA = """
local victims
if ARGV[1] == 'entry' then
  victims = {ARGV[2]}
else
  victims = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', '(' .. ARGV[2])
end
local gone = {}
for _, entry in ipairs(victims) do
  if redis.call('ZREM', KEYS[1], entry) == 1 then
    local mid = redis.call('HGET', KEYS[3], entry)
    local info = redis.call('HGET', KEYS[2], entry)
    redis.call('HDEL', KEYS[2], entry)
    redis.call('HDEL', KEYS[3], entry)
    if mid and redis.call('HINCRBY', KEYS[4], mid, -1) <= 0 then
      redis.call('HDEL', KEYS[4], mid)
      gone[#gone + 1] = info or ''
    end
  end
end
if redis.call('ZCARD', KEYS[1]) == 0 then
  redis.call('SREM', KEYS[5], ARGV[3])
  redis.call('DEL', KEYS[2], KEYS[3], KEYS[4])
end
return gone
"""


def _s(value: Any) -> str:
    return value.decode() if isinstance(value, (bytes, bytearray)) else str(value)


def _member(raw: Any) -> ChannelMember | None:
    try:
        decoded = decode_json(_s(raw))
    except (ValueError, TypeError):
        return None
    if not isinstance(decoded, dict) or decoded.get("id") is None:
        return None
    info = decoded.get("info")
    return ChannelMember(str(decoded["id"]), dict(info) if isinstance(info, dict) else {})


class RedisPresence:
    """A :class:`karu.reverb.PresenceBackend` shared by every node through Redis."""

    def __init__(
        self,
        client: Callable[[], Any],
        publish: Callable[[BroadcastMessage], Awaitable[None]],
        *,
        prefix: str,
        node_id: str,
        clock: Callable[[], datetime],
        ttl: float = 30.0,
        heartbeat: float = 10.0,
    ) -> None:
        self._client = client
        self._publish = publish
        self.prefix = prefix
        self.node_id = node_id
        self._clock = clock
        self.ttl = float(ttl)
        self.heartbeat = float(heartbeat)
        self.local: dict[tuple[str, str], tuple[ChannelMember, bool]] = {}
        self._chains: dict[tuple[str, str], asyncio.Task[Any]] = {}
        self._pending: set[asyncio.Task[Any]] = set()
        self._scripts: tuple[Any, Any, Any] | None = None
        self._loop_task: asyncio.Task[None] | None = None
        self._abandoned = False

    # -- keys / scripts ----------------------------------------------------------------------
    def _keys(self, channel: str) -> list[str]:
        p = f"{self.prefix}:presence"
        return [f"{p}:{channel}", f"{p}:info:{channel}", f"{p}:owner:{channel}",
                f"{p}:count:{channel}", f"{p}:index"]  # fmt: skip

    def _script(self, which: int) -> Any:
        client = self._client()
        if self._scripts is None or self._scripts[0] is not client:
            join, remove = client.register_script(_JOIN_LUA), client.register_script(_REMOVE_LUA)
            self._scripts = (client, join, remove)
        return self._scripts[which]

    def _entry(self, socket_id: str) -> str:
        return f"{self.node_id}/{socket_id}"

    def _now(self) -> float:
        return self._clock().timestamp()

    # -- scheduling (ordered per entry) ------------------------------------------------------
    def _schedule(
        self, key: tuple[str, str], work: Callable[[], Awaitable[None]]
    ) -> asyncio.Task[Any] | None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        previous = self._chains.get(key)

        async def run() -> None:
            if previous is not None:
                with contextlib.suppress(Exception):
                    await asyncio.shield(previous)
            try:
                await work()
            except Exception:
                _logger.warning("presence update failed for %s", key[0], exc_info=True)

        task = loop.create_task(run(), name=f"karu-presence:{key[0]}")
        self._chains[key] = task
        self._pending.add(task)

        def done(t: asyncio.Task[Any]) -> None:
            self._pending.discard(t)
            if self._chains.get(key) is t:
                del self._chains[key]

        task.add_done_callback(done)
        return task

    def enter(
        self, channel: str, socket_id: str, member: ChannelMember, *, announce: bool
    ) -> asyncio.Task[Any] | None:
        if self._abandoned:
            return None
        self.local[(channel, socket_id)] = (member, announce)
        return self._schedule((channel, socket_id), lambda: self._join(channel, socket_id))

    def leave(
        self, channel: str, socket_id: str, member: ChannelMember, *, announce: bool
    ) -> asyncio.Task[Any] | None:
        del member
        if self._abandoned:
            return None
        self.local.pop((channel, socket_id), None)
        entry = self._entry(socket_id)
        return self._schedule(
            (channel, socket_id), lambda: self._remove(channel, "entry", entry, announce)
        )

    async def settle(self, key: tuple[str, str] | None = None) -> None:
        """Wait for updates scheduled *before* this call: all, or one ``(channel, socket)``.

        Bounded on purpose: each chain's tail awaits its predecessors, so one wait on a
        snapshot of unfinished tasks covers earlier work. Re-gathering the live set (as
        heartbeats keep adding to it, or while a finished task is still in it) could spin.
        """
        if key is not None:
            tail = self._chains.get(key)
            if tail is not None and not tail.done():
                await asyncio.gather(tail, return_exceptions=True)
            return
        self._pending = {t for t in self._pending if not t.done()}
        if self._pending:
            await asyncio.gather(*list(self._pending), return_exceptions=True)
            self._pending = {t for t in self._pending if not t.done()}

    # -- redis operations --------------------------------------------------------------------
    async def _join(self, channel: str, socket_id: str) -> None:
        current = self.local.get((channel, socket_id))
        if current is None:
            return
        member, announce = current
        args = [self._entry(socket_id), repr(self._now()), encode_json_str(member.to_dict()),
                member.id, channel]  # fmt: skip
        added = int(await self._script(1)(keys=self._keys(channel), args=args))
        if added and announce:
            await self._publish(
                BroadcastMessage(
                    (channel,), MEMBER_ADDED, member.to_dict(), except_socket=socket_id
                )
            )

    async def _remove(self, channel: str, mode: str, target: str, announce: bool) -> None:
        gone = await self._script(2)(keys=self._keys(channel), args=[mode, target, channel])
        for raw in gone or ():
            member = _member(raw)
            if member is not None and announce:
                await self._publish(BroadcastMessage((channel,), MEMBER_REMOVED, member.to_dict()))

    async def members(self, channel: str) -> list[ChannelMember]:
        """Members with an entry heart-beaten within the TTL, unique by id, sorted by id."""
        client = self._client()
        zset, info = self._keys(channel)[:2]
        entries = await client.zrangebyscore(zset, repr(self._now() - self.ttl), "+inf")
        if not entries:
            return []
        seen: dict[str, ChannelMember] = {}
        for raw in await client.hmget(info, [_s(e) for e in entries]):
            member = _member(raw) if raw is not None else None
            if member is not None and member.id not in seen:
                seen[member.id] = member
        return [seen[key] for key in sorted(seen)]

    async def sweep(self) -> None:
        """Refresh this node's entries (re-joining reaped ones) and reap expired entries."""
        if self._abandoned:
            return
        refreshes = [
            self._schedule(key, lambda key=key: self._join(*key)) for key in list(self.local)
        ]
        await asyncio.gather(*(t for t in refreshes if t is not None), return_exceptions=True)
        cutoff = repr(self._now() - self.ttl)
        for raw in await self._client().smembers(f"{self.prefix}:presence:index"):
            await self._remove(_s(raw), "stale", cutoff, True)

    # -- lifecycle ---------------------------------------------------------------------------
    def start_soon(self) -> None:
        if self._abandoned or (self._loop_task is not None and not self._loop_task.done()):
            return
        with contextlib.suppress(RuntimeError):
            self._loop_task = asyncio.get_running_loop().create_task(
                self._heartbeat_loop(), name="karu-presence-heartbeat"
            )

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self.heartbeat)
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.warning("presence heartbeat failed", exc_info=True)

    async def stop(self) -> None:
        task, self._loop_task = self._loop_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self.settle()

    async def abandon(self) -> None:
        """Stop heart-beating *without* leaving (simulates a crashed node in tests)."""
        self._abandoned = True
        for task in list(self._pending):
            task.cancel()
        await self.stop()
        self.local.clear()
