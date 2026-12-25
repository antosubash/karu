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

__all__ = ["invoke_task", "run_by_hand", "run_due_tasks"]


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


class _Run:
    """One run of a task, with what its events and logs say about it."""

    def __init__(self, app: Any, task: ScheduledTask, *, by_hand: bool, level: str) -> None:
        self.app = app
        self.task = task
        self.by_hand = by_hand
        self.level = level
        self.label = task.display_name()
        self.start()

    def start(self) -> None:
        self.started_at = self.app.clock.now()
        self._t0 = time.perf_counter()

    @property
    def duration_ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000.0

    def log(self, event: str, *, level: str = "", **fields: Any) -> None:
        _log(self.app, level or self.level, f"schedule.task.{event}", task=self.label, **fields)

    async def emit(self, event: type, **fields: Any) -> None:
        """Dispatch a lifecycle event; a listener's error must not affect the task."""
        try:
            with _own_cancellation_fails():
                async with self.app.scope():
                    await self.app.events.dispatch(
                        event(task=self.task, by_hand=self.by_hand, **fields)
                    )
        except Exception as exc:
            await self.report(exc, "schedule.listener")

    async def report(self, error: Exception, phase: str) -> None:
        await self.app.error_reporter.report(error, phase=phase, task=self.label)

    async def execute(self) -> TaskOutcome:
        self.start()
        self.log("starting")
        await self.emit(ScheduledTaskStarting, started_at=self.started_at)
        try:
            with _own_cancellation_fails():
                async with self.app.scope():
                    await invoke_task(self.app, self.task)
        except Exception as exc:
            return await self.fail(exc)
        ms = self.duration_ms
        await self.emit(ScheduledTaskFinished, duration_ms=ms, started_at=self.started_at)
        self.log("finished", duration_ms=round(ms, 2))
        return TaskOutcome(self.label, "done", ms)

    async def skip(self, reason: str) -> TaskOutcome:
        await self.emit(ScheduledTaskSkipped, reason=reason)
        self.log("skipped", reason=reason)
        return TaskOutcome(self.label, "skipped", reason=reason)

    async def fail(self, error: Exception) -> TaskOutcome:
        ms = self.duration_ms
        await self.emit(
            ScheduledTaskFailed, error=error, duration_ms=ms, started_at=self.started_at
        )
        await self.report(error, "schedule")
        self.log("failed", level="warning", duration_ms=round(ms, 2))
        return TaskOutcome(self.label, "failed", ms, error=error)


async def _run_if_due(
    app: Any, task: ScheduledTask, key: str, current: datetime, level: str
) -> TaskOutcome | None:
    run = _Run(app, task, by_hand=False, level=level)
    try:
        with _own_cancellation_fails():
            async with app.scope():
                if not await task.is_due(current):
                    return None
    except Exception as exc:  # a filter; the other tasks must still run
        return await run.fail(exc)
    return await _run_guarded(run, key, current)


async def run_by_hand(app: Any, task: ScheduledTask, key: str) -> TaskOutcome:
    """Run a task whether or not it is due, unless it runs already and must not overlap."""
    return await _run_guarded(_Run(app, task, by_hand=True, level="info"), key, None)


async def _run_guarded(run: _Run, key: str, current: datetime | None) -> TaskOutcome:
    """Run a task unless a guard is in the way. ``current`` is the minute it was due."""
    task = run.task
    try:
        with _own_cancellation_fails():
            lock, reason = await acquire_schedule_guards(run.app, task, key, current)
    except Exception as exc:  # the cache; the other tasks must still run
        return await run.fail(exc)
    if reason:
        return await run.skip(reason)
    task._running = True
    try:
        return await run.execute()
    finally:
        task._running = False
        # A cancelled run can't stop its thread, so then the lock has to expire.
        if lock is not None and not task._in_thread:
            try:
                with _own_cancellation_fails():
                    await lock.release()
            except Exception as exc:
                await run.report(exc, "schedule.unlock")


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
