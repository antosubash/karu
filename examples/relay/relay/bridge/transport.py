"""Bridge transport contract and an in-process ``MemoryBroker`` implementation.

The transport owns the only cross-node state: per-channel sequence numbers, bounded
history, pub/sub fan-out, presence entries, and the live node registry. Two
implementations share one behavioural contract (``relay.bridge.contracts``):
``MemoryTransport`` (tests; several ``App`` instances share one ``MemoryBroker`` passed
in through ``Options.services``) and ``RedisTransport`` (production, multi-process).
"""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

__all__ = ["Frame", "MemoryBroker", "MemoryTransport", "PresenceEntry", "Transport"]

type Frame = tuple[str, int, str]
"""``(channel, seq, blob)`` delivered by ``Transport.listen``."""

type PresenceEntry = tuple[str, str, float]
"""``(conn_key, member_json, last_heartbeat_ts)``."""


@runtime_checkable
class Transport(Protocol):
    async def publish(self, channel: str, blob: str) -> int: ...
    def listen(self, stop: asyncio.Event) -> AsyncIterator[Frame]: ...
    async def history(self, channel: str, after_seq: int, limit: int) -> list[tuple[int, str]]: ...
    async def last_seq(self, channel: str) -> int: ...
    async def presence_add(self, channel: str, conn_key: str, member: str, ts: float) -> None: ...
    async def presence_touch(self, keys: list[tuple[str, str]], ts: float) -> None: ...
    async def presence_remove(self, channel: str, conn_key: str) -> bool: ...
    async def presence_entries(self, channel: str) -> list[PresenceEntry]: ...
    async def presence_channels(self) -> list[str]: ...
    async def node_heartbeat(self, node_id: str, info: str, ts: float, ttl: float) -> None: ...
    async def node_remove(self, node_id: str) -> None: ...
    async def nodes(self, now: float, ttl: float) -> list[tuple[str, str, float]]: ...
    async def close(self) -> None: ...


class MemoryBroker:
    """Shared in-process state standing in for Redis. Inject via ``Options(services=[...])``."""

    def __init__(self, history_max: int = 1000) -> None:
        self.history_max = history_max
        self.seq: dict[str, int] = defaultdict(int)
        self.hist: dict[str, deque[tuple[int, str]]] = {}
        self.subscribers: list[asyncio.Queue[Frame]] = []
        self.presence: dict[str, dict[str, tuple[str, float]]] = {}
        self.node_info: dict[str, tuple[str, float]] = {}
        self.published = 0


class MemoryTransport:
    """Transport over a ``MemoryBroker``; publish is atomic because asyncio is single-threaded."""

    def __init__(self, broker: MemoryBroker) -> None:
        self._b = broker
        self._queues: list[asyncio.Queue[Frame]] = []

    async def publish(self, channel: str, blob: str) -> int:
        b = self._b
        b.seq[channel] += 1
        seq = b.seq[channel]
        b.hist.setdefault(channel, deque(maxlen=b.history_max)).append((seq, blob))
        b.published += 1
        for q in list(b.subscribers):
            q.put_nowait((channel, seq, blob))
        return seq

    async def listen(self, stop: asyncio.Event) -> AsyncIterator[Frame]:
        q: asyncio.Queue[Frame] = asyncio.Queue()
        self._b.subscribers.append(q)
        self._queues.append(q)
        try:
            while not stop.is_set():
                try:
                    yield await asyncio.wait_for(q.get(), timeout=0.2)
                except TimeoutError:
                    continue
        finally:
            if q in self._b.subscribers:
                self._b.subscribers.remove(q)

    async def history(self, channel: str, after_seq: int, limit: int) -> list[tuple[int, str]]:
        items = [item for item in self._b.hist.get(channel, ()) if item[0] > after_seq]
        return items[:limit]

    async def last_seq(self, channel: str) -> int:
        return self._b.seq.get(channel, 0)

    async def presence_add(self, channel: str, conn_key: str, member: str, ts: float) -> None:
        self._b.presence.setdefault(channel, {})[conn_key] = (member, ts)

    async def presence_touch(self, keys: list[tuple[str, str]], ts: float) -> None:
        for channel, conn_key in keys:
            entries = self._b.presence.get(channel, {})
            if conn_key in entries:
                entries[conn_key] = (entries[conn_key][0], ts)

    async def presence_remove(self, channel: str, conn_key: str) -> bool:
        entries = self._b.presence.get(channel)
        if not entries or conn_key not in entries:
            return False
        del entries[conn_key]
        if not entries:
            del self._b.presence[channel]
        return True

    async def presence_entries(self, channel: str) -> list[PresenceEntry]:
        return [(k, m, ts) for k, (m, ts) in self._b.presence.get(channel, {}).items()]

    async def presence_channels(self) -> list[str]:
        return sorted(self._b.presence)

    async def node_heartbeat(self, node_id: str, info: str, ts: float, ttl: float) -> None:
        self._b.node_info[node_id] = (info, ts)

    async def node_remove(self, node_id: str) -> None:
        self._b.node_info.pop(node_id, None)

    async def nodes(self, now: float, ttl: float) -> list[tuple[str, str, float]]:
        live = [(n, info, ts) for n, (info, ts) in self._b.node_info.items() if ts >= now - ttl]
        return sorted(live)

    async def close(self) -> None:
        for q in self._queues:
            if q in self._b.subscribers:
                self._b.subscribers.remove(q)
        self._queues.clear()
