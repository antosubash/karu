"""Remembers how the last run of each scheduled task went, for the pages to read.

The scheduler runs in a process of its own, so this has to go through the database.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from karu import db, require_app
from karu.dates import now
from karu.schedule import (
    ScheduledTask,
    ScheduledTaskFailed,
    ScheduledTaskFinished,
    ScheduledTaskSkipped,
    ScheduledTaskStarting,
)
from sqlalchemy import select

from karu_admin.models import AdminTaskRun
from karu_admin.privacy import without_secrets

__all__ = [
    "is_late",
    "last_runs",
    "on_failed",
    "on_finished",
    "on_skipped",
    "on_starting",
    "task_id",
]

_TABLE = AdminTaskRun.__tablename__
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
    await _save(event.task, event.started_at, status="running", duration_ms=None, error=None)


async def on_finished(event: ScheduledTaskFinished) -> None:
    await _save(
        event.task,
        event.started_at,
        status="done",
        duration_ms=event.duration_ms,
        error=None,
        succeeded_at=event.started_at,
    )


async def on_failed(event: ScheduledTaskFailed) -> None:
    error = str(without_secrets(f"{type(event.error).__name__}: {event.error}"))
    # PostgreSQL refuses NUL in a text, and UTF-8 half a character.
    error = error.replace("\0", "?").encode("utf-8", "replace").decode("utf-8")
    await _save(
        event.task,
        event.started_at,
        status="failed",
        duration_ms=event.duration_ms,
        error=error[:_ERROR_LENGTH],
    )


async def on_skipped(event: ScheduledTaskSkipped) -> None:
    """Note that the scheduler is alive, although this task still runs."""
    await _runs_of(event.task).update({"seen_at": now()})


async def last_runs() -> dict[str, AdminTaskRun]:
    """Return the last run of every task that ran, by ``task_id()``."""
    async with db.session(read_only=True) as session:
        return {run.task: run for run in await session.scalars(select(AdminTaskRun))}


def is_late(task: ScheduledTask, run: AdminTaskRun) -> bool:
    """Tell whether the scheduler missed the task since, so that it may be down.

    Only the task itself knows when a filter such as ``weekdays()`` lets it run.
    """
    due = None if task.filter_labels else task.next_due(run.seen_at + _ROUNDING)
    return due is not None and due + _GRACE < now()


async def _save(task: ScheduledTask, started_at: datetime, **values: object) -> None:
    """Store a step of a run, unless a later run of the task has started since."""
    values |= {"started_at": started_at, "seen_at": now()}
    if not await _runs_of(task).where("started_at", "<=", started_at).update(values):
        await db.table(_TABLE).upsert([{"task": task_id(task), **values}], ["task"])


def _runs_of(task: ScheduledTask) -> db.Query:
    return db.table(_TABLE).where("task", task_id(task))
