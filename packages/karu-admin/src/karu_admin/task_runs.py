"""Remembers how the last run of each scheduled task went, for the pages to read.

The scheduler runs in a process of its own, so this has to go through the database.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from karu import db, require_app
from karu.schedule import (
    ScheduledTask,
    ScheduledTaskFailed,
    ScheduledTaskFinished,
    ScheduledTaskStarting,
)
from sqlalchemy import select

from karu_admin.models import AdminTaskRun
from karu_admin.privacy import without_secrets

__all__ = ["is_late", "last_runs", "on_failed", "on_finished", "on_starting", "task_id"]

_ERROR_LENGTH = 2000
_GRACE = timedelta(minutes=5)
_ROUNDING = timedelta(seconds=30)  # a run of nine o'clock can seem to start just before it


def task_id(task: ScheduledTask) -> str:
    """Return what names the task in the table and in addresses, the same in every process.

    It is a hash, because a command can have a secret among its arguments.
    """
    key = require_app("karu_admin").schedule.key_of(task)
    return hashlib.sha256(key.encode()).hexdigest()


async def on_starting(event: ScheduledTaskStarting) -> None:
    await _save(event.task, "running", started_at=_now())


async def on_finished(event: ScheduledTaskFinished) -> None:
    started_at = _now() - timedelta(milliseconds=event.duration_ms)
    await _save(
        event.task,
        "done",
        started_at=started_at,
        succeeded_at=started_at,
        duration_ms=event.duration_ms,
    )


async def on_failed(event: ScheduledTaskFailed) -> None:
    error = f"{type(event.error).__name__}: {event.error}"
    await _save(
        event.task,
        "failed",
        started_at=_now() - timedelta(milliseconds=event.duration_ms),
        duration_ms=event.duration_ms,
        error=str(without_secrets(error))[:_ERROR_LENGTH],
    )


async def last_runs() -> dict[str, AdminTaskRun]:
    """Return the last run of every task that ran, by ``task_id()``."""
    async with db.session(read_only=True) as session:
        return {run.task: run for run in await session.scalars(select(AdminTaskRun))}


def is_late(task: ScheduledTask, run: AdminTaskRun, now: datetime) -> bool:
    """Tell whether the task should have run again since, so that the scheduler may be down.

    Only the task itself knows when a filter such as ``weekdays()`` lets it run.
    """
    if task.filter_labels or run.status == "running":
        return False
    return task.next_due(run.started_at + _ROUNDING) + _GRACE < now


async def _save(
    task: ScheduledTask,
    status: str,
    *,
    started_at: datetime,
    succeeded_at: datetime | None = None,
    duration_ms: float | None = None,
    error: str | None = None,
) -> None:
    row = {
        "task": task_id(task),
        "status": status,
        "started_at": started_at,
        "duration_ms": duration_ms,
        "error": error,
    }
    if succeeded_at is not None:
        row["succeeded_at"] = succeeded_at
    await db.table("admin_task_runs").upsert(
        [row], ["task"], [name for name in row if name != "task"]
    )


def _now() -> datetime:
    return require_app("karu_admin").clock.now()
