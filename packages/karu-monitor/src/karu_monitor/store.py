"""Database queries and maintenance helpers for ``karu-monitor``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from karu import db
from sqlalchemy import delete, desc, exists, func, select

from karu_monitor.models import MonitorEntry, MonitorEntryTag
from karu_monitor.recorder import recording_paused

__all__ = [
    "ExceptionGroup",
    "OverviewStats",
    "clear_all",
    "entries_in_batch",
    "get_entry",
    "list_activity",
    "list_entries",
    "list_entries_after",
    "list_exception_groups",
    "overview_stats",
    "prune_before",
    "tags_for_entries",
]


@dataclass(frozen=True, slots=True)
class OverviewStats:
    """Summary counters and recent highlights for the ``/monitor`` overview page."""

    request_count: int
    query_count: int
    exception_count: int
    slow_request_count: int
    slow_query_count: int
    n_plus_one_count: int
    recent_requests: list[MonitorEntry]
    recent_slow_queries: list[MonitorEntry]
    recent_exceptions: list[MonitorEntry]


@dataclass(frozen=True, slots=True)
class ExceptionGroup:
    """Grouped exception summary keyed by ``family_hash``."""

    family_hash: str
    count: int
    last_seen: datetime
    latest_id: str
    summary: str
    short_name: str
    location: str


async def overview_stats() -> OverviewStats:
    """Return summary counts and recent activity for the overview dashboard."""
    with recording_paused():
        async with db.session(read_only=True) as session:
            req_count = int(
                await session.scalar(
                    select(func.count(MonitorEntry.id)).where(MonitorEntry.type == "request")
                )
                or 0
            )
            qry_count = int(
                await session.scalar(
                    select(func.count(MonitorEntry.id)).where(MonitorEntry.type == "query")
                )
                or 0
            )
            exc_count = int(
                await session.scalar(
                    select(func.count(MonitorEntry.id)).where(MonitorEntry.type == "exception")
                )
                or 0
            )
            slow_req_count = int(
                await session.scalar(
                    select(func.count(MonitorEntry.id))
                    .join(MonitorEntryTag, MonitorEntry.id == MonitorEntryTag.entry_id)
                    .where(MonitorEntry.type == "request", MonitorEntryTag.tag == "slow")
                )
                or 0
            )
            slow_qry_count = int(
                await session.scalar(
                    select(func.count(MonitorEntry.id))
                    .join(MonitorEntryTag, MonitorEntry.id == MonitorEntryTag.entry_id)
                    .where(MonitorEntry.type == "query", MonitorEntryTag.tag == "slow")
                )
                or 0
            )
            n1_count = int(
                await session.scalar(
                    select(func.count(MonitorEntry.id))
                    .join(MonitorEntryTag, MonitorEntry.id == MonitorEntryTag.entry_id)
                    .where(MonitorEntry.type == "query", MonitorEntryTag.tag == "n+1")
                )
                or 0
            )
            recent_requests = list(
                await session.scalars(
                    select(MonitorEntry)
                    .where(MonitorEntry.type == "request")
                    .order_by(desc(MonitorEntry.occurred_at), desc(MonitorEntry.id))
                    .limit(10)
                )
            )
            recent_slow_queries = list(
                await session.scalars(
                    select(MonitorEntry)
                    .where(
                        MonitorEntry.type == "query",
                        exists(
                            select(1).where(
                                MonitorEntryTag.entry_id == MonitorEntry.id,
                                MonitorEntryTag.tag.in_(("slow", "n+1", "error")),
                            )
                        ),
                    )
                    .order_by(desc(MonitorEntry.occurred_at), desc(MonitorEntry.id))
                    .limit(10)
                )
            )
            recent_exceptions = list(
                await session.scalars(
                    select(MonitorEntry)
                    .where(MonitorEntry.type == "exception")
                    .order_by(desc(MonitorEntry.occurred_at), desc(MonitorEntry.id))
                    .limit(10)
                )
            )
            return OverviewStats(
                request_count=req_count,
                query_count=qry_count,
                exception_count=exc_count,
                slow_request_count=slow_req_count,
                slow_query_count=slow_qry_count,
                n_plus_one_count=n1_count,
                recent_requests=recent_requests,
                recent_slow_queries=recent_slow_queries,
                recent_exceptions=recent_exceptions,
            )


async def list_entries(
    entry_type: str,
    *,
    tag: str | None = None,
    status: str | None = None,
    search: str | None = None,
    limit: int = 50,
) -> list[MonitorEntry]:
    """Return recent entries of ``entry_type`` with optional tag, status, and text filters."""
    with recording_paused():
        stmt = select(MonitorEntry).where(MonitorEntry.type == entry_type)
        if tag:
            stmt = stmt.join(MonitorEntryTag, MonitorEntry.id == MonitorEntryTag.entry_id).where(
                MonitorEntryTag.tag == tag
            )
        if status:
            stmt = stmt.where(MonitorEntry.status == status)
        if search:
            stmt = stmt.where(MonitorEntry.summary.ilike(f"%{search}%"))
        stmt = stmt.order_by(desc(MonitorEntry.occurred_at), desc(MonitorEntry.id)).limit(
            max(1, min(limit, 200))
        )
        async with db.session(read_only=True) as session:
            return list(await session.scalars(stmt))


async def list_activity(
    entry_types: tuple[str, ...],
    *,
    search: str | None = None,
    limit: int = 50,
) -> list[MonitorEntry]:
    """Return recent activity entries across ``entry_types``."""
    with recording_paused():
        stmt = select(MonitorEntry).where(MonitorEntry.type.in_(entry_types))
        if search:
            stmt = stmt.where(MonitorEntry.summary.ilike(f"%{search}%"))
        stmt = stmt.order_by(desc(MonitorEntry.occurred_at), desc(MonitorEntry.id)).limit(
            max(1, min(limit, 200))
        )
        async with db.session(read_only=True) as session:
            return list(await session.scalars(stmt))


async def list_exception_groups(*, limit: int = 50) -> list[ExceptionGroup]:
    """Return exceptions grouped by ``family_hash`` ordered by most recently seen."""
    with recording_paused():
        async with db.session(read_only=True) as session:
            grouped = (
                select(
                    MonitorEntry.family_hash,
                    func.count(MonitorEntry.id).label("cnt"),
                    func.max(MonitorEntry.occurred_at).label("last_seen"),
                    func.max(MonitorEntry.id).label("latest_id"),
                )
                .where(MonitorEntry.type == "exception", MonitorEntry.family_hash.is_not(None))
                .group_by(MonitorEntry.family_hash)
                .order_by(desc("last_seen"))
                .limit(max(1, min(limit, 200)))
            )
            rows = list((await session.execute(grouped)).all())
            if not rows:
                return []
            latest_ids = [str(r.latest_id) for r in rows]
            latest_by_id = {
                e.id: e
                for e in await session.scalars(
                    select(MonitorEntry).where(MonitorEntry.id.in_(latest_ids))
                )
            }
            groups: list[ExceptionGroup] = []
            for row in rows:
                latest = latest_by_id.get(str(row.latest_id))
                content: dict[str, Any] = latest.content if latest is not None else {}
                short_name = str(content.get("short_name", "Exception"))
                file_path = str(content.get("file", ""))
                line_no = content.get("line", "")
                location = f"{file_path}:{line_no}" if file_path else ""
                groups.append(
                    ExceptionGroup(
                        family_hash=str(row.family_hash),
                        count=int(row.cnt),
                        last_seen=row.last_seen,
                        latest_id=str(row.latest_id),
                        summary=latest.summary if latest is not None else short_name,
                        short_name=short_name,
                        location=location,
                    )
                )
            return groups


async def get_entry(entry_id: str) -> MonitorEntry | None:
    """Return a single ``MonitorEntry`` by ID, or ``None`` if not found."""
    with recording_paused():
        async with db.session(read_only=True) as session:
            return await session.get(MonitorEntry, entry_id)


async def entries_in_batch(batch_id: str) -> list[MonitorEntry]:
    """Return all entries sharing ``batch_id`` ordered chronologically."""
    with recording_paused():
        async with db.session(read_only=True) as session:
            return list(
                await session.scalars(
                    select(MonitorEntry)
                    .where(MonitorEntry.batch_id == batch_id)
                    .order_by(MonitorEntry.occurred_at, MonitorEntry.id)
                )
            )


async def list_entries_after(
    *,
    after_id: str | None = None,
    entry_type: str | None = None,
    limit: int = 50,
) -> list[MonitorEntry]:
    """Return entries ordered oldest-first after ``after_id`` (ULID cursor)."""
    bounded = max(1, min(limit, 200))
    with recording_paused():
        async with db.session(read_only=True) as session:
            stmt = select(MonitorEntry)
            if entry_type:
                stmt = stmt.where(MonitorEntry.type == entry_type)
            if after_id:
                stmt = stmt.where(MonitorEntry.id > after_id)
                stmt = stmt.order_by(MonitorEntry.id).limit(bounded)
                return list(await session.scalars(stmt))
            # Initial poll without a cursor: return the most recent entries in chronological order.
            stmt = stmt.order_by(desc(MonitorEntry.id)).limit(bounded)
            rows = list(await session.scalars(stmt))
            rows.reverse()
            return rows


async def tags_for_entries(entry_ids: list[str]) -> dict[str, list[str]]:
    """Return a mapping of ``entry_id -> sorted tags`` for the given IDs."""
    if not entry_ids:
        return {}
    with recording_paused():
        async with db.session(read_only=True) as session:
            rows = (
                await session.execute(
                    select(MonitorEntryTag.entry_id, MonitorEntryTag.tag).where(
                        MonitorEntryTag.entry_id.in_(entry_ids)
                    )
                )
            ).all()
            mapping: dict[str, list[str]] = {eid: [] for eid in entry_ids}
            for eid, tag in rows:
                mapping.setdefault(str(eid), []).append(str(tag))
            for tags in mapping.values():
                tags.sort()
            return mapping


async def prune_before(moment: datetime) -> int:
    """Delete entries older than ``moment`` along with their tags. Return deleted entry count."""
    with recording_paused():
        async with db.session() as session:
            expired_ids = select(MonitorEntry.id).where(MonitorEntry.occurred_at < moment)
            count = int(
                await session.scalar(
                    select(func.count(MonitorEntry.id)).where(MonitorEntry.occurred_at < moment)
                )
                or 0
            )
            if count == 0:
                return 0
            await session.execute(
                delete(MonitorEntryTag).where(MonitorEntryTag.entry_id.in_(expired_ids))
            )
            await session.execute(delete(MonitorEntry).where(MonitorEntry.occurred_at < moment))
            return count


async def clear_all() -> int:
    """Delete all stored monitor entries, tags, and aggregates. Return deleted entry count."""
    from karu_monitor.models import MonitorAggregate

    with recording_paused():
        async with db.session() as session:
            total = int(await session.scalar(select(func.count(MonitorEntry.id))) or 0)
            await session.execute(delete(MonitorEntryTag))
            await session.execute(delete(MonitorEntry))
            await session.execute(delete(MonitorAggregate))
            return total
