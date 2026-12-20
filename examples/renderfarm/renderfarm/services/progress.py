"""Progress snapshots read from the database + batch store (valid from *any* process)."""

from __future__ import annotations

from typing import Any

from karu import db, model, require_app
from renderfarm.models import Render
from renderfarm.models.render import STATUS_DONE, STATUS_FAILED
from renderfarm.services import frames

TERMINAL = (STATUS_DONE, STATUS_FAILED)


async def snapshot(render_id: int) -> dict[str, Any] | None:
    render = await model.query(Render).where("id", render_id).use_writer().first()
    if render is None:
        return None
    counts = await frames.status_counts(render_id)
    done = counts.get("done", 0)
    batch: dict[str, Any] | None = None
    if render.batch_id:
        found = await require_app("renderfarm.progress").queue.batches.find(render.batch_id)
        if found is not None:
            batch = {
                "id": found.id,
                "total": found.total_jobs,
                "pending": found.pending_jobs,
                "failed": found.failed_jobs,
                "progress": round(found.progress(), 1),
                "finished": found.finished(),
            }
    workers = await (
        db.table("frames")
        .where("render_id", render_id)
        .where_not_null("worker_pid")
        .distinct()
        .pluck("worker_pid")
    )
    return {
        "render_id": render_id,
        "status": render.status,
        "total_frames": render.total_frames,
        "frames": counts,
        "percent": round(100.0 * done / render.total_frames, 1) if render.total_frames else 100.0,
        "workers": sorted(int(w) for w in workers),
        "batch": batch,
        "checksum": render.checksum,
    }
