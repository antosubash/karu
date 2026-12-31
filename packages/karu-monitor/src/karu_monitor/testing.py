"""Test assertion helpers for ``karu-monitor``."""

from __future__ import annotations

from karu import db
from sqlalchemy import desc, exists, select

from karu_monitor.models import MonitorEntry, MonitorEntryTag
from karu_monitor.recorder import recording_paused

__all__ = [
    "assert_no_exceptions",
    "assert_no_n_plus_one",
    "assert_no_slow_queries",
    "assert_recorded",
]


async def assert_no_n_plus_one() -> None:
    """Fail if any recorded SQL query was flagged with the ``n+1`` tag."""
    with recording_paused():
        async with db.session(read_only=True) as session:
            rows = list(
                await session.scalars(
                    select(MonitorEntry)
                    .where(
                        MonitorEntry.type == "query",
                        exists(
                            select(1).where(
                                MonitorEntryTag.entry_id == MonitorEntry.id,
                                MonitorEntryTag.tag == "n+1",
                            )
                        ),
                    )
                    .order_by(desc(MonitorEntry.occurred_at), desc(MonitorEntry.id))
                    .limit(10)
                )
            )
    if rows:
        details = "; ".join(f"{r.summary} (batch={r.batch_id})" for r in rows)
        raise AssertionError(f"Expected no N+1 queries, found {len(rows)}: {details}")


async def assert_no_exceptions() -> None:
    """Fail if any ``exception`` entry was recorded."""
    with recording_paused():
        async with db.session(read_only=True) as session:
            rows = list(
                await session.scalars(
                    select(MonitorEntry)
                    .where(MonitorEntry.type == "exception")
                    .order_by(desc(MonitorEntry.occurred_at), desc(MonitorEntry.id))
                    .limit(10)
                )
            )
    if rows:
        details = "; ".join(r.summary for r in rows)
        raise AssertionError(f"Expected no recorded exceptions, found {len(rows)}: {details}")


async def assert_no_slow_queries(*, over_ms: float | None = None) -> None:
    """Fail if any slow SQL query was recorded.

    When ``over_ms`` is omitted, checks for queries tagged ``slow``. When provided, checks
    for any recorded ``query`` entry whose ``duration_ms > over_ms``.
    """
    with recording_paused():
        async with db.session(read_only=True) as session:
            stmt = select(MonitorEntry).where(MonitorEntry.type == "query")
            if over_ms is not None:
                stmt = stmt.where(MonitorEntry.duration_ms > over_ms)
            else:
                stmt = stmt.where(
                    exists(
                        select(1).where(
                            MonitorEntryTag.entry_id == MonitorEntry.id,
                            MonitorEntryTag.tag == "slow",
                        )
                    )
                )
            rows = list(
                await session.scalars(
                    stmt.order_by(desc(MonitorEntry.duration_ms), desc(MonitorEntry.id)).limit(10)
                )
            )
    if rows:
        details = "; ".join(
            f"{r.summary} ({r.duration_ms:.1f}ms)" if r.duration_ms is not None else r.summary
            for r in rows
        )
        threshold = f" > {over_ms}ms" if over_ms is not None else ""
        raise AssertionError(f"Expected no slow queries{threshold}, found {len(rows)}: {details}")


async def assert_recorded(
    entry_type: str,
    *,
    count: int | None = None,
    min_count: int = 1,
    tag: str | None = None,
) -> list[MonitorEntry]:
    """Assert that entries of ``entry_type`` were recorded and return them."""
    with recording_paused():
        async with db.session(read_only=True) as session:
            stmt = select(MonitorEntry).where(MonitorEntry.type == entry_type)
            if tag is not None:
                stmt = stmt.where(
                    exists(
                        select(1).where(
                            MonitorEntryTag.entry_id == MonitorEntry.id,
                            MonitorEntryTag.tag == tag,
                        )
                    )
                )
            rows = list(
                await session.scalars(
                    stmt.order_by(desc(MonitorEntry.occurred_at), desc(MonitorEntry.id))
                )
            )
    label = f"{entry_type!r}" + (f" with tag {tag!r}" if tag is not None else "")
    if count is not None:
        if len(rows) != count:
            raise AssertionError(f"Expected {count} {label} entries, found {len(rows)}.")
    elif len(rows) < min_count:
        raise AssertionError(f"Expected at least {min_count} {label} entries, found {len(rows)}.")
    return rows
