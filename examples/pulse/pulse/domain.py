"""Domain events dispatched through the Karu event dispatcher (JSON-safe dataclasses)."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["AlertTriggered", "EventsIngested"]


@dataclass(frozen=True, slots=True)
class EventsIngested:
    """Raised after a batch of metric events was persisted."""

    api_key_id: int
    accepted: int
    duplicates: int
    metrics: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AlertTriggered:
    """Raised when a rule breaches; handled by a *queued* listener on the Redis queue."""

    alert_id: int
    rule_id: int
    metric: str
    value: float
