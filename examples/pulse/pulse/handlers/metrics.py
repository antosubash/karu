"""Read APIs: summary (SWR cache), metric list, cursor-paginated rollups/events, NDJSON export."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, cast

from karu import date, db, model, number, task
from karu.web import BadRequestError, Request, Response, json_stream
from karu.web import json as json_response
from pulse.models import Event, Rollup
from pulse.rollups import rollup_view
from pulse.runtime import current_app
from pulse.schemas import EventListQuery, RollupQuery

__all__ = ["events", "export_events", "metrics", "rollups", "summary"]

SUMMARY_KEY = "summary:v1"


async def _compute_summary() -> dict[str, Any]:
    # ty infers ``T`` as the coroutine for ``Awaitable[T] | T`` callables (see FINDINGS), so cast.
    both = await task.both(lambda: model.query(Event).count(), _metric_stats)
    total_events, (metric_count, latest) = cast("tuple[int, tuple[int, Any]]", both)
    first = await model.query(Event).order_by("id", "asc").first()
    return {
        "events": total_events,
        "events_human": number.abbreviate(total_events),
        "events_pretty": number.format(total_events),
        "metrics": metric_count,
        "latest_bucket": latest.isoformat() if latest is not None else None,
        "since": first.ts.isoformat() if first is not None else None,
        "generated_at": date.now().isoformat(),
    }


async def _metric_stats() -> tuple[int, Any]:
    count = len(await db.table("rollups").select("metric").distinct().get())
    latest = await db.table("rollups").max("bucket")
    return count, latest


async def summary(r: Request) -> Response:
    """Stale-while-revalidate: <5s fresh, up to 60s served stale while one refresh runs."""
    cache = current_app().cache
    data = await cache.flexible(SUMMARY_KEY, 5.0, 60.0, _compute_summary)
    return json_response({"data": data})


async def metrics(r: Request) -> Response:
    cache = current_app().cache

    async def _load() -> list[dict[str, Any]]:
        rows = await (
            db.table("rollups")
            .select("metric", db.raw("sum(count) as events"), db.raw("max(bucket) as last_bucket"))
            .group_by("metric")
            .order_by("metric", "asc")
            .get()
        )
        return [
            {
                "metric": row["metric"],
                "events": int(row["events"]),
                "last_bucket": str(row["last_bucket"]),
            }
            for row in rows
        ]

    return json_response({"data": await cache.remember("metrics:list", 10.0, _load)})


async def rollups(r: Request) -> Response:
    q = await r.validate_query(RollupQuery)
    query = model.query(Rollup)
    if q.metric:
        query = query.where("metric", q.metric)
    if q.since:
        query = query.where("bucket", ">=", q.since)
    try:
        page = await query.cursor_paginate(
            order_column="bucket", direction="desc", cursor=q.cursor, per_page=q.limit
        )
    except ValueError as exc:
        raise BadRequestError("Invalid cursor.") from exc
    body = page.to_dict()
    body["data"] = [rollup_view(_as_row(item)) for item in body.pop("items")]
    return json_response(body)


def _as_row(item: Rollup) -> dict[str, Any]:
    return {
        "metric": item.metric,
        "bucket": item.bucket,
        "count": item.count,
        "sum": item.sum,
        "min": item.min,
        "max": item.max,
    }


async def events(r: Request) -> Response:
    q = await r.validate_query(EventListQuery)
    query = model.query(Event)
    if q.metric:
        query = query.where("metric", q.metric)
    try:
        page = await query.cursor_paginate(direction="desc", cursor=q.cursor, per_page=q.limit)
    except ValueError as exc:
        raise BadRequestError("Invalid cursor.") from exc
    return json_response(page.to_dict())


async def export_events(r: Request) -> Response:
    """NDJSON export streamed in keyset chunks (never materializes the whole table)."""
    q = await r.validate_query(EventListQuery)
    metric = q.metric

    async def _lines() -> AsyncIterator[dict[str, Any]]:
        last_id = 0
        while True:
            query = model.query(Event).where("id", ">", last_id).order_by("id", "asc").limit(500)
            if metric:
                query = query.where("metric", metric)
            chunk = await query.get()
            if not chunk:
                return
            for ev in chunk:
                yield {"id": ev.id, "metric": ev.metric, "value": ev.value, "ts": ev.ts.isoformat()}
            last_id = chunk[-1].id or last_id

    return json_stream(_lines())
