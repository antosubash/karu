"""Event listeners: queue lifecycle events (JobProcessed/JobFailed) and domain events."""

from __future__ import annotations

from karu import db, require_app
from karu.event import ListenerRegistration
from karu.queue import JobFailed, JobProcessed
from renderfarm.events import RenderCompleted
from renderfarm.jobs import assemble, render_frame
from renderfarm.models.render import STATUS_FAILED
from renderfarm.services import events_log, finalize, frames


async def on_job_failed(event: JobFailed) -> None:
    """Permanent failures: settle the frame (or the render) and try to finish the render."""
    env = event.envelope
    if env.job_name == render_frame.JOB_NAME:
        render_id, number = int(env.payload["render_id"]), int(env.payload["number"])
        await frames.failed(render_id, number, f"{type(event.err).__name__}: {event.err}")
        await events_log.record(render_id, "frame.failed", f"#{number}: {event.err}")
        await finalize.try_finalize(render_id)
    elif env.job_name == assemble.JOB_NAME:
        render_id = int(env.payload["render_id"])
        await db.table("renders").where("id", render_id).update({"status": STATUS_FAILED})
        await events_log.record(render_id, "render.assemble_failed", str(event.err))


async def on_job_processed(event: JobProcessed) -> None:
    env = event.envelope
    if env.job_name != render_frame.JOB_NAME:
        return
    render_id = int(env.payload["render_id"])
    kind = "frame.processed" if event.err is None else "frame.released"
    await events_log.record(render_id, kind, f"#{env.payload['number']} attempt {env.attempts}")


async def on_render_completed(event: RenderCompleted) -> None:
    await events_log.record(event.render_id, "render.completed", event.checksum)
    await require_app("renderfarm.listeners").cache.increment("renderfarm:stats:completed")


async def notify_render_completed(event: RenderCompleted) -> None:
    """Runs as a *queued* listener, i.e. inside whichever worker pops the notify job."""
    await events_log.record(event.render_id, "render.notified", f"{event.frames} frames")


LISTENERS = (
    ListenerRegistration(JobFailed, on_job_failed),
    ListenerRegistration(JobProcessed, on_job_processed),
    ListenerRegistration(RenderCompleted, on_render_completed),
    ListenerRegistration(
        RenderCompleted,
        notify_render_completed,
        queued=True,
        queue="notify",
        name="renderfarm.notify_render_completed",
    ),
)
