"""Query listener that records how reads/writes were routed (primary vs replica)."""

from __future__ import annotations

from dataclasses import dataclass, field

from karu.db import QueryEvent

__all__ = ["RoutingStats"]


@dataclass(slots=True)
class RoutingStats:
    """Process-local counters fed by a ``QueryListener`` (registered in bootstrap)."""

    writes: int = 0
    primary_reads: int = 0
    replica_reads: int = 0
    errors: int = 0
    recent: list[tuple[str, str]] = field(default_factory=list)

    def listener(self, event: QueryEvent) -> None:
        if event.error:
            self.errors += 1
        if event.is_write:
            self.writes += 1
            kind = "write"
        elif event.is_replica:
            self.replica_reads += 1
            kind = "replica"
        else:
            self.primary_reads += 1
            kind = "primary"
        self.recent.append((kind, event.sql[:80]))
        del self.recent[:-50]

    def snapshot(self) -> dict[str, int]:
        return {
            "writes": self.writes,
            "primary_reads": self.primary_reads,
            "replica_reads": self.replica_reads,
            "errors": self.errors,
        }

    def reset(self) -> None:
        self.writes = self.primary_reads = self.replica_reads = self.errors = 0
        self.recent.clear()
