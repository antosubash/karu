"""Workflow watcher capturing ``RunCompleted``, ``RunFailed``, and ``RunCancelled``."""

from __future__ import annotations

from karu.workflow import RunCancelled, RunCompleted, RunFailed

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_run_cancelled", "on_run_completed", "on_run_failed"]


def on_run_completed(event: RunCompleted) -> None:
    """Record a completed workflow run."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    batch.add(
        PendingEntry(
            type="workflow",
            summary=f"{event.workflow_name} (completed)",
            status="ok",
            family_hash=family_hash_of("workflow", event.workflow_name),
            tags=[f"workflow:{event.workflow_name}"],
            content={
                "workflow": event.workflow_name,
                "run_id": event.run_id,
                "status": "completed",
            },
        )
    )


def on_run_failed(event: RunFailed) -> None:
    """Record a failed workflow run."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    batch.add(
        PendingEntry(
            type="workflow",
            summary=f"{event.workflow_name} (failed)",
            status="failed",
            family_hash=family_hash_of("workflow", event.workflow_name),
            tags=[f"workflow:{event.workflow_name}", "error"],
            is_error=True,
            content={
                "workflow": event.workflow_name,
                "run_id": event.run_id,
                "status": "failed",
                "error": event.error,
            },
        )
    )


def on_run_cancelled(event: RunCancelled) -> None:
    """Record a cancelled workflow run."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    batch.add(
        PendingEntry(
            type="workflow",
            summary=f"{event.workflow_name} (cancelled)",
            status="cancelled",
            family_hash=family_hash_of("workflow", event.workflow_name),
            tags=[f"workflow:{event.workflow_name}", "cancelled"],
            content={
                "workflow": event.workflow_name,
                "run_id": event.run_id,
                "status": "cancelled",
                "reason": event.reason,
            },
        )
    )
