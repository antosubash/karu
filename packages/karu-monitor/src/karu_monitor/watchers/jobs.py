"""Queue job watcher capturing ``JobProcessing``, ``JobProcessed``, and ``JobFailed``."""

from __future__ import annotations

import time
from contextvars import ContextVar

from karu.queue import JobFailed, JobProcessed, JobProcessing

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_job_failed", "on_job_processed", "on_job_processing"]

_job_started_var: ContextVar[tuple[str, float] | None] = ContextVar(
    "karu_monitor_job_started", default=None
)


def on_job_processing(event: JobProcessing) -> None:
    """Mark job start time in the current unit's ContextVar."""
    if is_recording_paused():
        return
    _job_started_var.set((event.envelope.id, time.perf_counter()))


def on_job_processed(event: JobProcessed) -> None:
    """Record a completed (or retried) queued job execution."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    started = _job_started_var.get()
    duration_ms = 0.0
    if started is not None and started[0] == event.envelope.id:
        duration_ms = round((time.perf_counter() - started[1]) * 1000.0, 3)
        _job_started_var.set(None)

    env = event.envelope
    failed = event.err is not None
    tags = [f"queue:{env.queue}"]
    if failed:
        tags.append("error")

    batch.add(
        PendingEntry(
            type="job",
            summary=env.job_name,
            status="failed" if failed else "ok",
            duration_ms=duration_ms,
            family_hash=family_hash_of("job", env.job_name),
            tags=tags,
            is_error=failed,
            content={
                "job": env.job_name,
                "envelope_id": env.id,
                "queue": env.queue,
                "attempts": env.attempts,
                "duration_ms": duration_ms,
                "error": f"{type(event.err).__name__}: {event.err}" if event.err else None,
            },
        )
    )


def on_job_failed(event: JobFailed) -> None:
    """Record a permanently failed queued job."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    env = event.envelope
    err_text = f"{type(event.err).__name__}: {event.err}"
    batch.add(
        PendingEntry(
            type="job",
            summary=f"{env.job_name} (failed)",
            status="failed",
            family_hash=family_hash_of("job", env.job_name),
            tags=[f"queue:{env.queue}", "error", "permanent-failure"],
            is_error=True,
            content={
                "job": env.job_name,
                "envelope_id": env.id,
                "queue": env.queue,
                "attempts": env.attempts,
                "error": err_text,
            },
        )
    )
