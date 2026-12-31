"""Scheduled task watcher capturing finished, failed, and skipped schedule runs."""

from __future__ import annotations

from karu.schedule import (
    ScheduledTaskFailed,
    ScheduledTaskFinished,
    ScheduledTaskSkipped,
)

from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["on_task_failed", "on_task_finished", "on_task_skipped"]


def _task_label(task: object) -> str:
    display = getattr(task, "display_name", None)
    if callable(display):
        label = display()
        if isinstance(label, str) and label.strip():
            return label.strip()
    target = getattr(task, "target", None)
    if isinstance(target, str) and target.strip():
        return target.strip()
    return type(task).__name__


def _task_expr(task: object) -> str:
    expr = getattr(task, "expr", None)
    return expr if isinstance(expr, str) else ""


def on_task_finished(event: ScheduledTaskFinished) -> None:
    """Record a completed scheduled task run."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    label = _task_label(event.task)
    batch.add(
        PendingEntry(
            type="schedule",
            summary=label,
            status="ok",
            duration_ms=round(event.duration_ms, 3),
            family_hash=family_hash_of("schedule", label),
            tags=["schedule"],
            content={
                "task": label,
                "expression": _task_expr(event.task),
                "duration_ms": round(event.duration_ms, 3),
                "by_hand": event.by_hand,
            },
        )
    )


def on_task_failed(event: ScheduledTaskFailed) -> None:
    """Record a failed scheduled task run."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    label = _task_label(event.task)
    err_text = f"{type(event.error).__name__}: {event.error}"
    batch.add(
        PendingEntry(
            type="schedule",
            summary=f"{label} (failed)",
            status="failed",
            duration_ms=round(event.duration_ms, 3),
            family_hash=family_hash_of("schedule", label),
            tags=["schedule", "error"],
            is_error=True,
            content={
                "task": label,
                "expression": _task_expr(event.task),
                "duration_ms": round(event.duration_ms, 3),
                "by_hand": event.by_hand,
                "error": err_text,
            },
        )
    )


def on_task_skipped(event: ScheduledTaskSkipped) -> None:
    """Record a skipped scheduled task run."""
    if is_recording_paused():
        return
    batch = ensure_batch()
    if batch is None:
        return
    label = _task_label(event.task)
    batch.add(
        PendingEntry(
            type="schedule",
            summary=f"{label} (skipped)",
            status="skipped",
            family_hash=family_hash_of("schedule", label),
            tags=["schedule", "skipped"],
            content={
                "task": label,
                "expression": _task_expr(event.task),
                "reason": event.reason,
                "by_hand": event.by_hand,
            },
        )
    )
