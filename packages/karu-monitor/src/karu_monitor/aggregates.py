"""Time-bucketed Pulse-style aggregate rollups, leaderboards, and sparkline series."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from karu import db
from karu.dates import now
from sqlalchemy import delete, desc, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

from karu_monitor.models import MonitorAggregate, MonitorBase
from karu_monitor.privacy import family_hash_of, sanitize_text

__all__ = [
    "WINDOWS",
    "LeaderboardRow",
    "SeriesPoint",
    "WindowSummary",
    "clear_aggregates",
    "prune_aggregates_before",
    "record_batch_aggregates",
    "window_summary",
]

# window_name -> (span_seconds, bucket_period_seconds); each window yields ~60 buckets.
WINDOWS: dict[str, tuple[int, int]] = {
    "1h": (3600, 60),
    "6h": (21600, 360),
    "24h": (86400, 1440),
    "7d": (604800, 10080),
}
_PERIODS: tuple[int, ...] = tuple(period for _, period in WINDOWS.values())
_TOTAL_KEY = "_all_"
_MAX_KEY_BYTES = 500


@dataclass(frozen=True, slots=True)
class SeriesPoint:
    """One bucket in the throughput / error sparkline chart."""

    bucket: int
    requests: int
    errors: int
    height_pct: int
    error_height_pct: int


@dataclass(frozen=True, slots=True)
class LeaderboardRow:
    """Aggregated leaderboard entry (slowest route, slowest query, top exception, active user)."""

    key: str
    count: int
    avg_ms: float
    max_ms: float


@dataclass(frozen=True, slots=True)
class WindowSummary:
    """Pulse-style production health summary for a selected time window."""

    window: str
    total_requests: int
    error_requests: int
    error_rate_pct: float
    avg_request_ms: float
    max_request_ms: float
    series: list[SeriesPoint]
    slowest_routes: list[LeaderboardRow]
    slowest_queries: list[LeaderboardRow]
    top_exceptions: list[LeaderboardRow]
    active_users: list[LeaderboardRow]


def _align_bucket(epoch_s: int, period: int) -> int:
    return (epoch_s // period) * period


async def record_batch_aggregates(
    entries: Sequence[Any],
    *,
    session: AsyncSession | None = None,
) -> None:
    """Fold ``entries`` into multi-resolution time buckets and upsert into ``monitor_aggregates``.

    Caller is expected to run inside ``recording_paused()``.
    """
    if not entries:
        return

    from karu.log import scrub_value

    from karu_monitor.privacy import extra_secret_keys

    secret_keys = extra_secret_keys()
    # Fold in memory first so each batch writes one row per (bucket, period, type, key).
    acc: dict[tuple[int, int, str, str], list[Any]] = {}

    def _add(ts: int, agg_type: str, key: str, value: float) -> None:
        scrubbed_key = str(scrub_value(key, extra_secret_keys=secret_keys))
        cleaned = sanitize_text(scrubbed_key, max_bytes=_MAX_KEY_BYTES)
        khash = family_hash_of("agg", agg_type, cleaned)
        for period in _PERIODS:
            bucket = _align_bucket(ts, period)
            slot_key = (bucket, period, agg_type, khash)
            slot = acc.get(slot_key)
            if slot is None:
                acc[slot_key] = [cleaned, 1, value, value]
            else:
                slot[1] += 1
                slot[2] += value
                if value > slot[3]:
                    slot[3] = value

    for entry in entries:
        ts = int(entry.occurred_at.timestamp())
        dur = float(entry.duration_ms or 0.0)
        if entry.type == "request":
            _add(ts, "request", _TOTAL_KEY, dur)
            route_key = entry.content.get("route") or entry.summary
            method = entry.content.get("method", "")
            label = (
                f"{method} {route_key}".strip() if entry.content.get("route") else str(route_key)
            )
            _add(ts, "route_request", label, dur)
            if entry.is_error:
                _add(ts, "error_request", _TOTAL_KEY, dur)
            if entry.user_id:
                _add(ts, "user_request", str(entry.user_id), dur)
        elif entry.type == "query":
            norm_sql = str(entry.content.get("normalized_sql") or entry.summary)
            _add(ts, "query", norm_sql, dur)
        elif entry.type == "exception":
            short_name = str(entry.content.get("short_name") or entry.summary)
            loc_file = str(entry.content.get("file") or "")
            loc_line = entry.content.get("line")
            if loc_file and loc_line:
                label = f"{short_name} ({loc_file}:{loc_line})"
            elif loc_file:
                label = f"{short_name} ({loc_file})"
            else:
                label = short_name
            _add(ts, "exception", label, 1.0)
        elif entry.type == "job":
            job_name = str(entry.content.get("job") or entry.summary)
            _add(ts, "job", job_name, dur)
        elif entry.type == "http_client":
            host = str(entry.content.get("host") or entry.summary)
            _add(ts, "http_client", host, dur)
        elif entry.type == "cache":
            op = str(entry.status or "other")
            _add(ts, "cache", op, 1.0)

    if not acc:
        return

    # Sort deterministically by PK to avoid PostgreSQL multi-row upsert deadlocks.
    rows = [
        {
            "bucket": bucket,
            "period": period,
            "type": agg_type,
            "key_hash": khash,
            "key": val[0],
            "count": val[1],
            "sum_value": val[2],
            "max_value": val[3],
        }
        for (bucket, period, agg_type, khash), val in sorted(acc.items())
    ]

    async def _upsert(sess: AsyncSession) -> None:
        agg_table = MonitorBase.metadata.tables["monitor_aggregates"]
        bind = sess.get_bind()
        dialect_name = bind.dialect.name if bind is not None else "sqlite"
        chunk_size = 100
        for offset in range(0, len(rows), chunk_size):
            chunk = rows[offset : offset + chunk_size]
            if dialect_name == "postgresql":
                stmt = pg_insert(agg_table).values(chunk)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["bucket", "period", "type", "key_hash"],
                    set_={
                        "count": agg_table.c.count + stmt.excluded.count,
                        "sum_value": agg_table.c.sum_value + stmt.excluded.sum_value,
                        "max_value": func.greatest(agg_table.c.max_value, stmt.excluded.max_value),
                    },
                )
            else:
                stmt = sqlite_insert(agg_table).values(chunk)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["bucket", "period", "type", "key_hash"],
                    set_={
                        "count": agg_table.c.count + stmt.excluded.count,
                        "sum_value": agg_table.c.sum_value + stmt.excluded.sum_value,
                        "max_value": func.max(agg_table.c.max_value, stmt.excluded.max_value),
                    },
                )
            await sess.execute(stmt)

    if session is not None:
        await _upsert(session)
    else:
        async with db.session() as own_session:
            await _upsert(own_session)


async def window_summary(window: str = "1h", *, limit: int = 8) -> WindowSummary:
    """Compute throughput series, error rate, and top leaderboards for ``window``."""
    from karu_monitor.recorder import recording_paused

    win = window if window in WINDOWS else "1h"
    span_s, period = WINDOWS[win]
    now_epoch = int(now().timestamp())
    end_bucket = _align_bucket(now_epoch, period)
    start_bucket = end_bucket - span_s + period

    with recording_paused():
        async with db.session(read_only=True) as session:
            req_rows = (
                await session.execute(
                    select(
                        MonitorAggregate.bucket,
                        MonitorAggregate.count,
                        MonitorAggregate.sum_value,
                        MonitorAggregate.max_value,
                    ).where(
                        MonitorAggregate.period == period,
                        MonitorAggregate.type == "request",
                        MonitorAggregate.bucket >= start_bucket,
                        MonitorAggregate.bucket <= end_bucket,
                    )
                )
            ).all()
            err_rows = (
                await session.execute(
                    select(MonitorAggregate.bucket, MonitorAggregate.count).where(
                        MonitorAggregate.period == period,
                        MonitorAggregate.type == "error_request",
                        MonitorAggregate.bucket >= start_bucket,
                        MonitorAggregate.bucket <= end_bucket,
                    )
                )
            ).all()

            req_by_bucket = {int(r.bucket): int(r.count) for r in req_rows}
            err_by_bucket = {int(r.bucket): int(r.count) for r in err_rows}
            total_reqs = sum(req_by_bucket.values())
            total_errs = sum(err_by_bucket.values())
            total_sum_ms = sum(float(r.sum_value) for r in req_rows)
            max_ms = max((float(r.max_value) for r in req_rows), default=0.0)
            avg_ms = (total_sum_ms / total_reqs) if total_reqs else 0.0
            err_rate = (total_errs / total_reqs * 100.0) if total_reqs else 0.0

            buckets = list(range(start_bucket, end_bucket + period, period))
            peak = max((req_by_bucket.get(b, 0) for b in buckets), default=0)
            series = [
                SeriesPoint(
                    bucket=b,
                    requests=req_by_bucket.get(b, 0),
                    errors=err_by_bucket.get(b, 0),
                    height_pct=round(req_by_bucket.get(b, 0) / peak * 100) if peak else 0,
                    error_height_pct=round(err_by_bucket.get(b, 0) / peak * 100) if peak else 0,
                )
                for b in buckets
            ]

            slowest_routes = await _leaderboard(
                session,
                period,
                start_bucket,
                end_bucket,
                "route_request",
                order_by="max",
                limit=limit,
            )
            slowest_queries = await _leaderboard(
                session, period, start_bucket, end_bucket, "query", order_by="max", limit=limit
            )
            top_exceptions = await _leaderboard(
                session,
                period,
                start_bucket,
                end_bucket,
                "exception",
                order_by="count",
                limit=limit,
            )
            active_users = await _leaderboard(
                session,
                period,
                start_bucket,
                end_bucket,
                "user_request",
                order_by="count",
                limit=limit,
            )

            return WindowSummary(
                window=win,
                total_requests=total_reqs,
                error_requests=total_errs,
                error_rate_pct=round(err_rate, 2),
                avg_request_ms=round(avg_ms, 2),
                max_request_ms=round(max_ms, 2),
                series=series,
                slowest_routes=slowest_routes,
                slowest_queries=slowest_queries,
                top_exceptions=top_exceptions,
                active_users=active_users,
            )


async def _leaderboard(
    session: Any,  # noqa: ANN401
    period: int,
    start_bucket: int,
    end_bucket: int,
    agg_type: str,
    *,
    order_by: str,
    limit: int,
) -> list[LeaderboardRow]:
    total_count = func.sum(MonitorAggregate.count).label("total_count")
    total_sum = func.sum(MonitorAggregate.sum_value).label("total_sum")
    peak_val = func.max(MonitorAggregate.max_value).label("peak_val")
    label_key = func.max(MonitorAggregate.key).label("label_key")
    sort_col = desc(peak_val) if order_by == "max" else desc(total_count)

    stmt = (
        select(label_key, total_count, total_sum, peak_val)
        .where(
            MonitorAggregate.period == period,
            MonitorAggregate.type == agg_type,
            MonitorAggregate.bucket >= start_bucket,
            MonitorAggregate.bucket <= end_bucket,
        )
        .group_by(MonitorAggregate.key_hash)
        .order_by(sort_col)
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    out: list[LeaderboardRow] = []
    for row in rows:
        cnt = int(row.total_count or 0)
        avg = (float(row.total_sum or 0.0) / cnt) if cnt else 0.0
        out.append(
            LeaderboardRow(
                key=str(row.label_key or ""),
                count=cnt,
                avg_ms=round(avg, 2),
                max_ms=round(float(row.peak_val or 0.0), 2),
            )
        )
    return out


async def prune_aggregates_before(moment: datetime) -> int:
    """Delete aggregate rows older than ``moment``."""
    from karu_monitor.recorder import recording_paused

    cutoff_epoch = int(moment.timestamp())
    with recording_paused():
        async with db.session() as session:
            count = int(
                await session.scalar(
                    select(func.count())
                    .select_from(MonitorAggregate)
                    .where(MonitorAggregate.bucket < cutoff_epoch)
                )
                or 0
            )
            if count == 0:
                return 0
            await session.execute(
                delete(MonitorAggregate).where(MonitorAggregate.bucket < cutoff_epoch)
            )
            return count


async def clear_aggregates() -> int:
    """Delete all stored aggregate rows."""
    from karu_monitor.recorder import recording_paused

    with recording_paused():
        async with db.session() as session:
            count = int(
                await session.scalar(select(func.count()).select_from(MonitorAggregate)) or 0
            )
            await session.execute(delete(MonitorAggregate))
            return count
