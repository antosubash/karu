"""Cross-node presence: transport-backed membership with heartbeat timestamps and a reaper.

Each subscribed connection owns one entry ``<node>/<conn>`` per presence channel, scored by
its last heartbeat (``karu.date.now()``, so ``TestClient.travel()`` drives expiry in tests).
A member is "present" while any of their entries is fresh. ``presence.joined`` fires when a
member's first entry appears; ``presence.left`` fires when the last one goes away, either
gracefully (unsubscribe/disconnect/shutdown) or because a dead node stopped heart-beating
and some *other* node's reaper removed the stale entries. ``presence_remove`` reports
whether this caller removed the entry, so exactly one node announces each departure.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from karu import date
from karu._internal.json import decode_json, encode_json_str
from karu.reverb import ChannelMember
from relay.bridge.transport import Transport

__all__ = ["PresenceTracker", "is_presence_channel"]

type PublishFn = Callable[..., Awaitable[int]]


def is_presence_channel(channel: str) -> bool:
    return channel.startswith("presence-")


def _now() -> float:
    return date.now().timestamp()


class PresenceTracker:
    def __init__(self, transport: Transport, node_id: str, ttl: float, publish: PublishFn) -> None:
        self._t = transport
        self._node = node_id
        self._ttl = ttl
        self._publish = publish
        self.local: dict[tuple[str, str], str] = {}  # (channel, conn_key) -> member id

    def conn_key(self, conn_id: str) -> str:
        return f"{self._node}/{conn_id}"

    async def members(self, channel: str) -> list[dict[str, Any]]:
        """Globally present members (unique by id), ignoring entries past the TTL."""
        cutoff = _now() - self._ttl
        seen: dict[str, dict[str, Any]] = {}
        for _key, raw, ts in await self._t.presence_entries(channel):
            if ts < cutoff:
                continue
            member = decode_json(raw)
            if isinstance(member, dict) and str(member.get("id")) not in seen:
                seen[str(member.get("id"))] = member
        return sorted(seen.values(), key=lambda m: str(m["id"]))

    async def _member_ids(self, channel: str) -> set[str]:
        return {str(m["id"]) for m in await self.members(channel)}

    async def join(
        self, channel: str, conn_id: str, member: ChannelMember, *, origin: Any = None
    ) -> bool:
        """Record presence; publish ``presence.joined`` if the member was not yet present."""
        already = member.id in await self._member_ids(channel)
        key = self.conn_key(conn_id)
        payload = {"id": member.id, "info": dict(member.info), "node": self._node}
        await self._t.presence_add(channel, key, encode_json_str(payload), _now())
        self.local[(channel, key)] = member.id
        if not already:
            # Like Pusher/Reverb member_added: everyone but the joining socket.
            await self._publish(channel, "presence.joined", payload, origin=origin)
        return not already

    async def leave(self, channel: str, conn_id: str) -> bool:
        key = self.conn_key(conn_id)
        member_id = self.local.pop((channel, key), None)
        if member_id is None:
            return False
        removed = await self._t.presence_remove(channel, key)
        return removed and await self._announce_if_gone(channel, member_id)

    async def _announce_if_gone(self, channel: str, member_id: str) -> bool:
        if member_id in await self._member_ids(channel):
            return False
        await self._publish(channel, "presence.left", {"id": member_id, "node": self._node})
        return True

    async def heartbeat(self) -> int:
        keys = list(self.local)
        await self._t.presence_touch(keys, _now())
        return len(keys)

    async def reap(self) -> list[tuple[str, str]]:
        """Remove entries whose node stopped heart-beating; announce members that left."""
        cutoff = _now() - self._ttl
        departed: list[tuple[str, str]] = []
        for channel in await self._t.presence_channels():
            for key, raw, ts in await self._t.presence_entries(channel):
                if ts >= cutoff or not await self._t.presence_remove(channel, key):
                    continue
                member = decode_json(raw)
                member_id = str(member.get("id")) if isinstance(member, dict) else ""
                if member_id and await self._announce_if_gone(channel, member_id):
                    departed.append((channel, member_id))
        return departed

    async def leave_all(self) -> None:
        for channel, key in list(self.local):
            conn_id = key.split("/", 1)[1]
            await self.leave(channel, conn_id)
