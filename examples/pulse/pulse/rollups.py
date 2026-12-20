"""Idempotent minute-bucket rollups computed from raw events."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from karu import date, db, numeric

__all__ = ["minute_floor", "recompute", "rollup_view"]


def minute_floor(moment: datetime) -> datetime:
    return moment.replace(second=0, microsecond=0)


async def recompute(since: datetime) -> list[dict[str, Any]]:
    """Recompute aggregates for every bucket >= ``since`` and upsert them (safe to re-run).

    Re-aggregating from the source rows (rather than adding deltas) makes this idempotent, so
    the in-process tick, ``schedule:run`` and the ``pulse:rollup`` command can overlap safely.
    """
    rows = await (
        db.table("events")
        .select(
            "metric",
            "bucket",
            db.raw("count(*) as count"),
            db.raw("sum(value) as sum"),
            db.raw("min(value) as min"),
            db.raw("max(value) as max"),
        )
        .where("bucket", ">=", minute_floor(since))
        .group_by("metric", "bucket")
        .order_by("bucket", "asc")
        .get()
    )
    if not rows:
        return []
    now = date.now()
    payload = [
        {
            "metric": r["metric"],
            "bucket": r["bucket"],
            "count": int(r["count"]),
            "sum": float(r["sum"]),
            "min": float(r["min"]),
            "max": float(r["max"]),
            "updated_at": now,
        }
        for r in rows
    ]
    await db.table("rollups").upsert(
        payload, ["metric", "bucket"], ["count", "sum", "min", "max", "updated_at"]
    )
    return payload


def rollup_view(row: dict[str, Any]) -> dict[str, Any]:
    """Public JSON shape of a rollup row with a fixed-precision decimal average."""
    count = int(row["count"])
    total = numeric.parse(row["sum"])
    avg = numeric.quantize(total / count, 4) if count else numeric.zero()
    bucket = row["bucket"]
    return {
        "metric": row["metric"],
        "bucket": bucket.isoformat() if isinstance(bucket, datetime) else str(bucket),
        "count": count,
        "sum": float(row["sum"]),
        "min": float(row["min"]),
        "max": float(row["max"]),
        "avg": numeric.to_json_str(avg),
    }
