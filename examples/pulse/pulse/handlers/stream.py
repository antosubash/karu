"""Server-Sent Events dashboard stream and signed shareable links."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from karu import db, log
from karu.web import Request, Response, SSEEvent, event_stream
from karu.web import json as json_response
from pulse.hub import LiveHub
from pulse.rollups import rollup_view
from pulse.schemas import ShareRequest, StreamQuery
from pulse.settings import PulseSettings

__all__ = ["share", "stream"]

SNAPSHOT_ROWS = 10
POLL_SLICE = 1.0


async def _snapshot(metric: str | None) -> list[dict[str, Any]]:
    query = db.table("rollups")
    if metric:
        query = query.where("metric", metric)
    rows = await query.order_by("bucket", "desc").limit(SNAPSHOT_ROWS).get()
    return [rollup_view(row) for row in reversed(rows)]


async def stream(r: Request) -> Response:
    """Live rollups as SSE: ``snapshot`` frames first, then one ``rollup`` frame per change."""
    q = await r.validate_query(StreamQuery)
    metric = r.path_params.get("metric") or None
    app = r.app
    hub = app.services_of(LiveHub)
    keepalive = app.services_of(PulseSettings).sse_keepalive

    async def frames() -> AsyncIterator[SSEEvent]:
        sent = 0
        idle = 0.0
        # Subscribe before reading the snapshot so no frame is lost in between.
        async with hub.subscribe(metric) as sub:
            yield SSEEvent(comment="pulse stream", retry=2000)
            if q.snapshot:
                for row in await _snapshot(metric):
                    yield SSEEvent(
                        event="snapshot", data=row, id=f"{row['metric']}@{row['bucket']}"
                    )
            while not app.stop_event.is_set():
                frame = await sub.next(POLL_SLICE)
                if frame is None:
                    idle += POLL_SLICE
                    if idle >= keepalive:
                        idle = 0.0
                        yield SSEEvent(comment="keepalive")
                    continue
                idle = 0.0
                sent += 1
                yield SSEEvent(
                    event="rollup", data=frame, id=f"{frame['metric']}@{frame['bucket']}"
                )
                if q.limit is not None and sent >= q.limit:
                    yield SSEEvent(event="end", data={"frames": sent, "dropped": sub.dropped})
                    return
        log.info("stream.closed", frames=sent)

    return event_stream(frames())


async def share(r: Request) -> Response:
    """Mint a temporary signed URL for the read-only live stream (no API key needed to open)."""
    body = await r.validate(ShareRequest)
    settings = r.app.services_of(PulseSettings)
    ttl = float(body.ttl_seconds or settings.share_ttl_seconds)
    params: dict[str, Any] = {}
    if body.limit is not None:
        params["limit"] = body.limit
    if body.metric:
        url = r.app.urls.temporary_signed_route(
            "api.stream.metric", ttl, metric=body.metric, **params
        )
    else:
        url = r.app.urls.temporary_signed_route("api.stream.all", ttl, **params)
    return json_response({"url": url, "expires_in": ttl})
