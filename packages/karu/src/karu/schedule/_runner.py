"""Execute due scheduled tasks inside isolated scopes and report each outcome."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from karu.schedule._events import (
    ScheduledTaskFailed,
    ScheduledTaskFinished,
    ScheduledTaskSkipped,
    ScheduledTaskStarting,
    ScheduleRunReport,
    TaskOutcome,
)
from karu.schedule._helpers import acquire_schedule_guards

if TYPE_CHECKING:
    from karu.schedule.schedule import ScheduledTask

__all__ = ["invoke_task", "run_due_tasks"]


def _log(app: Any, level: str, event: str, **fields: Any) -> None:
    log_fn = getattr(getattr(app, "logger", None), level, None)
    if callable(log_fn):
        with contextlib.suppress(Exception):
            log_fn(event, **fields)


async def invoke_task(app: Any, task: ScheduledTask) -> None:
    if task.kind == "call":
        result = task.target(*task.args, **task.kwargs)
        if inspect.isawaitable(result):
            await result
        return
    if task.kind == "job":
        target = task.target
        is_factory = isinstance(target, type) or (
            callable(target) and not hasattr(target, "handle")
        )
        job_obj = target() if is_factory else target
        await app.queue.dispatch(job_obj, queue=task.queue)
        return
    from karu.console.runner import Console

    runner = Console(app=app, commands=app.commands)
    exit_code = await runner.arun((str(task.target), *(str(a) for a in task.args)))
    if exit_code != 0:
        raise RuntimeError(f"Scheduled command {task.target!r} exited with code {exit_code}.")


async def _run_one(app: Any, task: ScheduledTask, label: str) -> TaskOutcome:
    t0 = time.perf_counter()
    try:
        await app.events.dispatch(ScheduledTaskStarting(task=task))
        async with app.scope():
            await invoke_task(app, task)
        duration_ms = (time.perf_counter() - t0) * 1000.0
        await app.events.dispatch(ScheduledTaskFinished(task=task, duration_ms=duration_ms))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        duration_ms = (time.perf_counter() - t0) * 1000.0
        await app.events.dispatch(
            ScheduledTaskFailed(task=task, error=exc, duration_ms=duration_ms)
        )
        await app.error_reporter.report(exc, phase="schedule", task=label)
        _log(app, "warning", "schedule.task.failed", task=label, duration_ms=round(duration_ms, 2))
        return TaskOutcome(label, "failed", duration_ms, error=exc)
    _log(app, "info", "schedule.task.finished", task=label, duration_ms=round(duration_ms, 2))
    return TaskOutcome(label, "done", duration_ms)


async def run_due_tasks(
    app: Any, tasks: list[ScheduledTask], current: datetime
) -> ScheduleRunReport:
    report = ScheduleRunReport()
    for task in tasks:
        label = task.display_name()
        ok, lock, reason = await acquire_schedule_guards(app, task, label, current)
        if not ok:
            await app.events.dispatch(ScheduledTaskSkipped(task=task, reason=reason))
            _log(app, "info", "schedule.task.skipped", task=label, reason=reason)
            report.outcomes.append(TaskOutcome(label, "skipped", reason=reason))
            continue
        _log(app, "info", "schedule.task.starting", task=label)
        try:
            report.outcomes.append(await _run_one(app, task, label))
        finally:
            if lock is not None:
                await lock.release()
    return report
