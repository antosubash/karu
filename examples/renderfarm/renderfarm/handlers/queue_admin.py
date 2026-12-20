"""Queue introspection + failed-job management over HTTP (mirrors ``queue:failed|retry``)."""

from __future__ import annotations

from typing import Any

from karu import task
from karu.queue import Failer
from karu.queue._failed_fmt import format_failed_records
from karu.queue.contracts import QueueError
from karu.web import Request, Response, abort
from karu.web import json as json_response

QUEUES = ("frames", "assemble", "notify", "probe", "default")


def _conn(r: Request) -> str:
    return r.query_params.get("connection") or r.app.queue.default_connection


async def stats(r: Request) -> Response:
    manager = r.app.queue
    out: dict[str, Any] = {}
    for conn in ("database", "redis"):
        if conn not in manager.driver_names():
            continue
        pending = await task.map(
            QUEUES, lambda q, c=conn: manager.pending_count(q, connection=c), concurrency=5
        )
        out[conn] = {
            "pending": dict(zip(QUEUES, pending, strict=True)),
            "failed": await manager.failed_count(connection=conn),
        }
    completed = await r.app.cache.get("renderfarm:stats:completed", 0)
    return json_response({"connections": out, "completed_renders": completed})


async def failed(r: Request) -> Response:
    drv = r.app.queue.use(_conn(r))
    rows = await drv.failed_jobs() if isinstance(drv, Failer) else []
    return json_response({"failed": format_failed_records(rows)})


async def retry(r: Request) -> Response:
    try:
        env = await r.app.queue.retry_failed(r.path_value("uuid"), connection=_conn(r))
    except QueueError as exc:
        return abort(404, str(exc))
    return json_response({"retried": env.id, "job": env.job_name}, status=202)
