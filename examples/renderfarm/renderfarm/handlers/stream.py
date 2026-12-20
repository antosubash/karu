"""Server-Sent Events: live per-render progress, polled from the DB so it works cross-process."""

from __future__ import annotations

from collections.abc import AsyncIterator

from karu import task
from karu.web import Request, Response, SSEEvent, abort, event_stream
from renderfarm.services import progress

POLL_SECONDS = 0.2
HEARTBEAT_EVERY = 25  # polls
MAX_SECONDS = 120.0


async def render_events(r: Request) -> Response:
    render_id = r.path_int("render")
    first = await progress.snapshot(render_id)
    if first is None:
        return abort(404, "Render not found.")
    poll = float(r.query_params.get("poll", POLL_SECONDS) or POLL_SECONDS)
    max_seconds = float(r.query_params.get("max", MAX_SECONDS) or MAX_SECONDS)

    async def gen() -> AsyncIterator[SSEEvent]:
        seq, last, idle, waited = 0, None, 0, 0.0
        snap = first
        while True:
            if snap != last:
                seq += 1
                last, idle = snap, 0
                yield SSEEvent(data=snap, event="progress", id=str(seq))
            else:
                idle += 1
                if idle % HEARTBEAT_EVERY == 0:
                    yield SSEEvent(comment="keep-alive")
            if snap["status"] in progress.TERMINAL:
                yield SSEEvent(data=snap, event="done", id=str(seq + 1))
                return
            if waited >= max_seconds:
                yield SSEEvent(data={"reason": "max-duration"}, event="timeout")
                return
            await task.sleep(poll)
            waited += poll
            snap = await progress.snapshot(render_id) or snap

    return event_stream(gen())
