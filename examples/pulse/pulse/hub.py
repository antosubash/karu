"""In-process pub/sub hub feeding SSE dashboards (one instance per App via services)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

__all__ = ["LiveHub", "Subscription"]


@dataclass(slots=True, eq=False)
class Subscription:
    """A bounded per-subscriber mailbox; oldest frames are dropped when the consumer lags."""

    metric: str | None
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=lambda: asyncio.Queue(maxsize=256))
    dropped: int = 0

    def offer(self, frame: dict[str, Any]) -> None:
        if self.queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self.queue.get_nowait()
            self.dropped += 1
        self.queue.put_nowait(frame)

    async def next(self, timeout: float) -> dict[str, Any] | None:
        try:
            return await asyncio.wait_for(self.queue.get(), timeout=timeout)
        except TimeoutError:
            return None


class LiveHub:
    """Fan-out of rollup frames to SSE subscribers in this process.

    Every server process runs its own tick that re-reads rollups from the database and
    publishes only buckets whose aggregate changed, so dashboards stay live across processes.
    """

    def __init__(self) -> None:
        self._subs: set[Subscription] = set()
        self._seen: dict[tuple[str, str], tuple[int, float]] = {}
        self.published = 0

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    @contextlib.asynccontextmanager
    async def subscribe(self, metric: str | None = None) -> AsyncIterator[Subscription]:
        sub = Subscription(metric)
        self._subs.add(sub)
        try:
            yield sub
        finally:
            self._subs.discard(sub)

    def changed(self, metric: str, bucket: str, count: int, total: float) -> bool:
        """Record the latest signature of a bucket; True when it differs from the last seen."""
        sig = (count, total)
        key = (metric, bucket)
        if self._seen.get(key) == sig:
            return False
        self._seen[key] = sig
        if len(self._seen) > 4096:
            for stale in list(self._seen)[:1024]:
                del self._seen[stale]
        return True

    def publish(self, frame: dict[str, Any]) -> int:
        """Deliver ``frame`` to matching subscribers and return how many received it."""
        delivered = 0
        for sub in tuple(self._subs):
            if sub.metric is None or sub.metric == frame.get("metric"):
                sub.offer(frame)
                delivered += 1
        self.published += 1
        return delivered
