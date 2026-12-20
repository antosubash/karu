"""Frame state transitions (atomic single-statement SQL so concurrent workers never clash)."""

from __future__ import annotations

import os
from typing import Any

from karu import date, db
from renderfarm.models.frame import (
    FRAME_DONE,
    FRAME_FAILED,
    FRAME_PENDING,
    FRAME_RETRYING,
    FRAME_RUNNING,
)


async def begin(render_id: int, number: int) -> dict[str, Any] | None:
    """Mark a frame as running, bump ``runs`` and record which worker pid picked it up."""
    query = db.table("frames").where("render_id", render_id).where("number", number)
    updated = await query.increment(
        "runs",
        1,
        {"status": FRAME_RUNNING, "worker_pid": os.getpid(), "started_at": date.now()},
    )
    if not updated:
        return None
    return await query.use_writer().first()


async def done(frame_id: int, *, path: str, checksum: str) -> None:
    await (
        db.table("frames")
        .where("id", frame_id)
        .update(
            {
                "status": FRAME_DONE,
                "path": path,
                "checksum": checksum,
                "error": None,
                "finished_at": date.now(),
            }
        )
    )


async def retrying(frame_id: int, error: str) -> None:
    await (
        db.table("frames")
        .where("id", frame_id)
        .update({"status": FRAME_RETRYING, "error": error[:500]})
    )


async def failed(render_id: int, number: int, error: str) -> int:
    return await (
        db.table("frames")
        .where("render_id", render_id)
        .where("number", number)
        .where_in("status", [FRAME_PENDING, FRAME_RUNNING, FRAME_RETRYING])
        .update({"status": FRAME_FAILED, "error": error[:500], "finished_at": date.now()})
    )


async def status_counts(render_id: int) -> dict[str, int]:
    rows = (
        await db.table("frames")
        .where("render_id", render_id)
        .select("status")
        .add_select(db.raw("COUNT(*) AS n"))
        .group_by("status")
        .use_writer()
        .get()
    )
    return {str(row["status"]): int(row["n"]) for row in rows}
