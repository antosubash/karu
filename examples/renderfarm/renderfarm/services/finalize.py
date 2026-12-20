"""Cross-process render finalisation.

``DatabaseBatchStore`` fires ``then``/``catch``/``finally`` only inside the process that
dispatched the batch (see FINDINGS.md), so completion detection lives in the database: the
frame job that settles the *last* frame wins an atomic status claim and chains the assembly.
"""

from __future__ import annotations

from karu import date, db, log, require_app
from renderfarm.models.frame import FRAME_DONE, FRAME_FAILED, FRAME_UNSETTLED
from renderfarm.models.render import (
    STATUS_ASSEMBLING,
    STATUS_FAILED,
    STATUS_RUNNING,
)
from renderfarm.services import events_log


async def try_finalize(render_id: int) -> str:
    """Return one of ``waiting`` / ``failed`` / ``claimed`` / ``lost`` for the caller."""
    frames = db.table("frames").where("render_id", render_id).use_writer()
    if await frames.where_in("status", list(FRAME_UNSETTLED)).exists():
        return "waiting"
    failed = await (
        db.table("frames")
        .where("render_id", render_id)
        .where("status", FRAME_FAILED)
        .use_writer()
        .count()
    )
    renders = db.table("renders").where("id", render_id)
    if failed:
        flipped = await renders.where("status", STATUS_RUNNING).update(
            {"status": STATUS_FAILED, "finished_at": date.now()}
        )
        if flipped:
            await events_log.record(render_id, "render.failed", f"{failed} frame(s) failed")
        return "failed"
    done = await (
        db.table("frames")
        .where("render_id", render_id)
        .where("status", FRAME_DONE)
        .use_writer()
        .count()
    )
    total = await db.table("renders").where("id", render_id).use_writer().value("total_frames")
    if int(total or 0) != done:
        return "waiting"
    claimed = await (
        db.table("renders")
        .where("id", render_id)
        .where_in("status", [STATUS_RUNNING, STATUS_FAILED])
        .update({"status": STATUS_ASSEMBLING, "finished_at": None})
    )
    if not claimed:
        return "lost"
    from renderfarm.jobs.assemble import AssembleRender
    from renderfarm.jobs.publish import PublishThumbnail

    app = require_app("renderfarm.finalize")
    connection = str(
        await db.table("renders").where("id", render_id).use_writer().value("connection")
    )
    await (
        app.queue.chain(
            [AssembleRender(render_id=render_id), PublishThumbnail(render_id=render_id)],
        )
        .on_connection(connection)
        .dispatch(after_commit=False)
    )
    log.info("render.assembly_chained", render_id=render_id)
    await events_log.record(render_id, "render.assembling")
    return "claimed"
