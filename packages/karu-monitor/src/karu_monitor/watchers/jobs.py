"""Queue job watcher capturing ``JobProcessing``, ``JobProcessed``, and ``JobFailed``."""

from __future__ import annotations

import time
from contextvars import ContextVar

from karu.queue import JobFailed, JobProcessed, JobProcessing

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_job_failed", "on_job_processed", "on_job_processing"]

# Copy-on-write stack of (envelope_id, perf_counter) so nested sync/inline jobs never clobber.
_job_started_var: ContextVar[tuple[tuple[str, float], ...]] = ContextVar(
    "karu_monitor_job_started", default=()
)


def _pop_start(envelope_id: str) -> float | None:
    stack = _job_started_var.get()
    for idx in range(len(stack) - 1, -1, -1):
        if stack[idx][0] == envelope_id:
            started_at = stack[idx][1]
            _job_started_var.set(stack[:idx] + stack[idx + 1 :])
            return started_at
    return None


def on_job_processing(event: JobProcessing) -> None:
    """Push job start time onto the current unit's copy-on-write ContextVar stack."""
    if is_recording_paused():
        return
    stack = _job_started_var.get()
    _job_started_var.set((*stack, (event.envelope.id, time.perf_counter())))


def on_job_processed(event: JobProcessed) -> None:
    """Record a completed (or retried) queued job execution, merging with any ``JobFailed`` row."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    started = _pop_start(event.envelope.id)
    duration_ms = round((time.perf_counter() - started) * 1000.0, 3) if started is not None else 0.0

    env = event.envelope
    # Permanent failures dispatch JobFailed immediately before JobProcessed(err=...); merge into
    # that existing entry instead of recording a duplicate job row and double-counting aggregates.
    if event.err is not None:
        for existing in reversed(batch.entries):
            if existing.type == "job" and existing.content.get("envelope_id") == env.id:
                existing.duration_ms = duration_ms
                existing.content["duration_ms"] = duration_ms
                return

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
