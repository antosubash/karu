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

__all__ = ["invoke_task", "run_due_tasks"]


def _log(app: Any, level: str, event: str, **fields: Any) -> None:
    log_fn = getattr(getattr(app, "logger", None), level, None)
    if callable(log_fn):
        with contextlib.suppress(Exception):
            log_fn(event, **fields)


class _ThreadLeftRunning(asyncio.CancelledError):
    """The run was cancelled while its sync function was running in a thread."""


async def invoke_task(app: Any, task: ScheduledTask) -> None:
    if task.kind == "call":
        if inspect.iscoroutinefunction(task.target):
            result = task.target(*task.args, **task.kwargs)
        else:  # in a thread, so that it doesn't hold up the other minutes
            try:
                result = await asyncio.to_thread(task.target, *task.args, **task.kwargs)
            except asyncio.CancelledError as exc:
                raise (_ThreadLeftRunning() if being_cancelled() else exc) from None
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
            await app.events.dispatch(event)
    except Exception as exc:
        await app.error_reporter.report(exc, phase="schedule.listener", task=label)


async def _run_one(app: Any, task: ScheduledTask, label: str) -> TaskOutcome:
    t0 = time.perf_counter()
    _log(app, "info", "schedule.task.starting", task=label)
    await _emit(app, label, ScheduledTaskStarting(task=task))
    try:
        with _own_cancellation_fails():
            async with app.scope():
                await invoke_task(app, task)
    except Exception as exc:
        return await _failed(app, task, label, exc, t0)
    duration_ms = (time.perf_counter() - t0) * 1000.0
    await _emit(app, label, ScheduledTaskFinished(task=task, duration_ms=duration_ms))
    _log(app, "info", "schedule.task.finished", task=label, duration_ms=round(duration_ms, 2))
    return TaskOutcome(label, "done", duration_ms)


async def _failed(
    app: Any, task: ScheduledTask, label: str, error: Exception, t0: float
) -> TaskOutcome:
    duration_ms = (time.perf_counter() - t0) * 1000.0
    event = ScheduledTaskFailed(task=task, error=error, duration_ms=duration_ms)
    await _emit(app, label, event)
    await app.error_reporter.report(error, phase="schedule", task=label)
    _log(app, "warning", "schedule.task.failed", task=label, duration_ms=round(duration_ms, 2))
    return TaskOutcome(label, "failed", duration_ms, error=error)


async def _run_if_due(
    app: Any, task: ScheduledTask, key: str, current: datetime
) -> TaskOutcome | None:
    label = task.display_name()
    t0 = time.perf_counter()
    try:
        with _own_cancellation_fails():
            async with app.scope():
                if not await task.is_due(current):
                    return None
            lock, reason = await acquire_schedule_guards(app, task, key, current)
    except Exception as exc:  # a filter or the cache; the other tasks must still run
        return await _failed(app, task, label, exc, t0)
    if reason:
        await _emit(app, label, ScheduledTaskSkipped(task=task, reason=reason))
        _log(app, "info", "schedule.task.skipped", task=label, reason=reason)
        return TaskOutcome(label, "skipped", reason=reason)
    task._running = True
    try:
        return await _run_one(app, task, label)
    except _ThreadLeftRunning:
        lock = None  # the thread can't be stopped, so the lock has to expire
        raise
    finally:
        task._running = False
        if lock is not None:
            try:
                with _own_cancellation_fails():
                    await lock.release()
            except Exception as exc:
                await app.error_reporter.report(exc, phase="schedule.unlock", task=label)


async def run_due_tasks(
    app: Any, keyed_tasks: list[tuple[str, ScheduledTask]], current: datetime
) -> ScheduleRunReport:
    """Run the tasks that are due, one after another; ``keyed_tasks`` pairs each with its key."""
    if keyed_tasks:
        require_croniter()
    report = ScheduleRunReport()
    for key, task in keyed_tasks:
        outcome = await _run_if_due(app, task, key, current)
        if outcome is not None:
            report.outcomes.append(outcome)
    return report
