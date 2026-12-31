"""Live Server-Sent Events stream for ``karu-monitor``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from karu.web import Request, Response
from karu.web.sse import SSEEvent, event_stream

from karu_monitor.models import MonitorEntry
from karu_monitor.store import list_entries_after

__all__ = ["stream"]

_POLL_INTERVAL_SECONDS = 1.0
_MAX_POLLS = 60  # Bound stream lifetime (~60s) so EventSource reconnects and re-checks authz.
_BATCH_LIMIT = 50
_STREAM_HEADERS = {
    "Cache-Control": "no-cache, no-store",
    "X-Accel-Buffering": "no",
}


def _serialize_entry(entry: MonitorEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "batch_id": entry.batch_id,
        "type": entry.type,
        "summary": entry.summary,
        "status": entry.status,
        "duration_ms": entry.duration_ms,
        "occurred_at": entry.occurred_at.isoformat(),
    }


async def stream(request: Request) -> Response:
    """Stream newly recorded monitor entries as Server-Sent Events.

    Query parameters:
      - ``after``: ULID entry ID cursor (falls back to ``Last-Event-ID`` header).
      - ``type``: optional entry type filter (e.g. ``request``, ``query``, ``exception``).
      - ``once``: when truthy (``1`` / ``true``), emit a single poll pass and close.
    """
    cursor = (
        request.query_params.get("after") or request.headers.get("last-event-id") or ""
    ).strip() or None
    entry_type = request.query_params.get("type", "").strip() or None
    once = request.query_params.get("once", "").strip().lower() in ("1", "true", "yes")
    max_polls = 1 if once else _MAX_POLLS

    async def _events() -> AsyncIterator[SSEEvent]:
        nonlocal cursor
        for poll_index in range(max_polls):
            entries = await list_entries_after(
                after_id=cursor,
                entry_type=entry_type,
                limit=_BATCH_LIMIT,
            )
            if entries:
                for entry in entries:
                    cursor = entry.id
                    yield SSEEvent(
                        id=entry.id,
                        event="entry",
                        data=_serialize_entry(entry),
                    )
            else:
                yield SSEEvent(comment="ping")

            if poll_index + 1 < max_polls:
                await asyncio.sleep(_POLL_INTERVAL_SECONDS)

    return event_stream(_events(), headers=_STREAM_HEADERS)
