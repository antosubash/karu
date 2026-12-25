"""Execute due scheduled tasks inside isolated scopes and report each outcome."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
from collections.abc import Generator
from datetime import datetime
from typing import TYPE_CHECKING, Any

from karu._internal.callables import await_if_needed
from karu._internal.signals import being_cancelled
from karu.schedule._events import (
    ScheduledTaskFailed,
    ScheduledTaskFinished,
    ScheduledTaskSkipped,
    ScheduledTaskStarting,
    ScheduleRunReport,
    TaskOutcome,
)
from karu.schedule._helpers import acquire_schedule_guards, require_croniter

if TYPE_CHECKING:
    from karu.schedule.schedule import ScheduledTask

__all__ = ["invoke_task", "run_due_tasks", "run_task"]


def _log(app: Any, level: str, event: str, **fields: Any) -> None:
    log_fn = getattr(getattr(app, "logger", None), level, None)
    if callable(log_fn):
        with contextlib.suppress(Exception):
            log_fn(event, **fields)


def _call_in_thread(task: ScheduledTask) -> Any:
    task._in_thread = True
    try:
        return task.target(*task.args, **task.kwargs)
    finally:
        task._in_thread = False


async def invoke_task(app: Any, task: ScheduledTask) -> None:
    if task.kind == "call":
        if inspect.iscoroutinefunction(task.target):
            result = task.target(*task.args, **task.kwargs)
        else:  # in a thread, so that it doesn't hold up the other minutes
            result = await asyncio.to_thread(_call_in_thread, task)
        await await_if_needed(result)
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
    argv = (str(task.target), *(str(a) for a in task.args))
    exit_code = await runner.arun(argv, enter_app=False)  # the app is running already
    if exit_code != 0:
        raise RuntimeError(f"Scheduled command {task.target!r} exited with code {exit_code}.")


@contextlib.contextmanager
def _own_cancellation_fails() -> Generator[None]:
    """Turn a ``CancelledError`` that app code caused itself into an ordinary error."""
    try:
        yield
    except asyncio.CancelledError as exc:
        if being_cancelled():
            raise
        raise RuntimeError("Cancelled by its own code.") from exc


async def _emit(app: Any, label: str, event: Any) -> None:
    """Dispatch a lifecycle event; a listener's error must not affect the task."""
    try:
        with _own_cancellation_fails():
            async with app.scope():
                await app.events.dispatch(event)
    except Exception as exc:
        await app.error_reporter.report(exc, phase="schedule.listener", task=label)


async def _run_one(app: Any, task: ScheduledTask, label: str, level: str) -> TaskOutcome:
    started_at, t0 = app.clock.now(), time.perf_counter()
    _log(app, level, "schedule.task.starting", task=label)
    await _emit(app, label, ScheduledTaskStarting(task=task, started_at=started_at))
    try:
        with _own_cancellation_fails():
            async with app.scope():
                await invoke_task(app, task)
    except Exception as exc:
        return await _failed(app, task, label, exc, started_at, t0)
    duration_ms = (time.perf_counter() - t0) * 1000.0
    await _emit(
        app, label, ScheduledTaskFinished(task=task, duration_ms=duration_ms, started_at=started_at)
    )
    _log(app, level, "schedule.task.finished", task=label, duration_ms=round(duration_ms, 2))
    return TaskOutcome(label, "done", duration_ms)


async def _failed(
    app: Any, task: ScheduledTask, label: str, error: Exception, started_at: datetime, t0: float
) -> TaskOutcome:
    duration_ms = (time.perf_counter() - t0) * 1000.0
    event = ScheduledTaskFailed(
        task=task, error=error, duration_ms=duration_ms, started_at=started_at
    )
    await _emit(app, label, event)
    await app.error_reporter.report(error, phase="schedule", task=label)
    _log(app, "warning", "schedule.task.failed", task=label, duration_ms=round(duration_ms, 2))
    return TaskOutcome(label, "failed", duration_ms, error=error)


async def _run_if_due(
    app: Any, task: ScheduledTask, key: str, current: datetime, level: str
) -> TaskOutcome | None:
    started_at, t0 = app.clock.now(), time.perf_counter()
    try:
        with _own_cancellation_fails():
            async with app.scope():
                if not await task.is_due(current):
                    return None
    except Exception as exc:  # a filter; the other tasks must still run
        return await _failed(app, task, task.display_name(), exc, started_at, t0)
    return await run_task(app, task, key, current=current, level=level)


async def run_task(
    app: Any,
    task: ScheduledTask,
    key: str,
    *,
    current: datetime | None = None,
    level: str = "info",
) -> TaskOutcome:
    """Run a task unless a guard is in the way. ``current`` is the minute it was scheduled for."""
    label = task.display_name()
    started_at, t0 = app.clock.now(), time.perf_counter()
    try:
        with _own_cancellation_fails():
            lock, reason = await acquire_schedule_guards(app, task, key, current)
    except Exception as exc:  # the cache; the other tasks must still run
        return await _failed(app, task, label, exc, started_at, t0)
    if reason:
        await _emit(app, label, ScheduledTaskSkipped(task=task, reason=reason))
        _log(app, level, "schedule.task.skipped", task=label, reason=reason)
        return TaskOutcome(label, "skipped", reason=reason)
    task._running = True
    try:
        return await _run_one(app, task, label, level)
    finally:
        task._running = False
        # A cancelled run can't stop its thread, so then the lock has to expire.
        if lock is not None and not task._in_thread:
            try:
                with _own_cancellation_fails():
                    await lock.release()
            except Exception as exc:
                await app.error_reporter.report(exc, phase="schedule.unlock", task=label)


async def run_due_tasks(
    app: Any,
    keyed_tasks: list[tuple[str, ScheduledTask]],
    current: datetime,
    *,
    printed: bool = False,
) -> ScheduleRunReport:
    """Run the tasks that are due, one after another; ``keyed_tasks`` pairs each with its key."""
    if keyed_tasks:
        require_croniter()
    report = ScheduleRunReport()
    level = "debug" if printed else "info"
    for key, task in keyed_tasks:
        outcome = await _run_if_due(app, task, key, current, level)
        if outcome is not None:
            report.outcomes.append(outcome)
    return report
