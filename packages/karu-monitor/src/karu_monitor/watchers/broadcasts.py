"""Broadcast watcher capturing ``BroadcastDispatched`` events."""

from __future__ import annotations

from karu.broadcast import BroadcastDispatched

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_broadcast_dispatched"]


def on_broadcast_dispatched(event: BroadcastDispatched) -> None:
    """Record a published WebSocket broadcast event."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    channels_str = ", ".join(event.channels)
    batch.add(
        PendingEntry(
            type="broadcast",
            summary=f"{event.event_name} -> {channels_str}"[:500],
            status="ok",
            family_hash=family_hash_of("broadcast", event.event_name),
            tags=[f"broadcast:{event.event_name}", f"driver:{event.driver}"],
            content={
                "event": event.event_name,
                "channels": list(event.channels),
                "driver": event.driver,
            },
        )
    )
