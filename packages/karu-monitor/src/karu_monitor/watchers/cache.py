"""Cache watcher capturing ``CacheEvent`` hits, misses, writes, and forgets."""

from __future__ import annotations

from karu.cache import CacheEvent

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_cache_event"]


def on_cache_event(event: CacheEvent) -> None:
    """Record a cache operation (hit, miss, write, forget)."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    batch.add(
        PendingEntry(
            type="cache",
            summary=f"{event.operation}: {event.key}"[:500],
            status=event.operation,
            family_hash=family_hash_of("cache", event.operation, event.key),
            tags=[f"cache:{event.operation}", f"store:{event.store}"],
            content={
                "operation": event.operation,
                "key": event.key,
                "store": event.store,
                "hit": event.hit,
            },
        )
    )
