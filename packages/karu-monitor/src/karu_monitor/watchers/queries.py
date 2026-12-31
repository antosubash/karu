"""SQL query watcher capturing ``QueryEvent`` instances into the active batch."""

from __future__ import annotations

from karu.db import QueryEvent

from karu_monitor.privacy import family_hash_of, is_monitor_sql, normalize_sql
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_query"]


def on_query(event: QueryEvent) -> None:
    """Record a SQL query into the active batch (synchronous, zero I/O)."""
    if is_recording_paused():
        return
    sql = event.sql or ""
    if is_monitor_sql(sql):
        return
    batch = ensure_batch()
    if batch is None:
        return

    normalized = normalize_sql(sql)
    fhash = family_hash_of("query", event.dialect, normalized)
    tags = [f"dialect:{event.dialect}"]
    if event.is_write:
        tags.append("write")
    if event.is_replica:
        tags.append("replica")
    if event.error:
        tags.append("error")

    batch.query_count += 1
    batch.query_duration_ms += event.duration_ms
    batch.add(
        PendingEntry(
            type="query",
            summary=normalized[:500],
            status="error" if event.error else "ok",
            duration_ms=round(event.duration_ms, 3),
            family_hash=fhash,
            tags=tags,
            is_error=bool(event.error),
            content={
                "sql": sql,
                "normalized_sql": normalized,
                "params": event.params,
                "dialect": event.dialect,
                "is_write": event.is_write,
                "is_replica": event.is_replica,
                "error": event.error,
            },
        )
    )
