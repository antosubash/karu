"""Cron-based task scheduler with lazy croniter import and cache-backed overlap locks."""

from __future__ import annotations

import asyncio
import inspect
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Self

from karu.queue.job import job_name_of
from karu.schedule._helpers import (
    acquire_schedule_guards,
    eval_predicate,
    normalize_day,
    parse_hhmm,
    require_croniter,
)

__all__ = [
    "Schedule",
    "ScheduledTask",
    "ScheduledTaskFailed",
    "ScheduledTaskFinished",
    "ScheduledTaskStarting",
]


@dataclass(frozen=True, slots=True)
class ScheduledTaskStarting:
    """Dispatched immediately before a scheduled task runs."""

    task: ScheduledTask


@dataclass(frozen=True, slots=True)
class ScheduledTaskFinished:
    """Dispatched after a scheduled task completes without raising."""

    task: ScheduledTask
    duration_ms: float


@dataclass(frozen=True, slots=True)
class ScheduledTaskFailed:
    """Dispatched when a scheduled task raises an exception."""

    task: ScheduledTask
    error: BaseException
    duration_ms: float


class ScheduledTask:
    """Fluent descriptor for a scheduled callable, queued job, or console command."""

    def __init__(
        self,
        kind: Literal["call", "job", "command"],
        target: Any,
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        *,
        queue: str | None = None,
    ) -> None:
        self.kind = kind
        self.target = target
        self.args = args
        self.kwargs: dict[str, Any] = dict(kwargs) if kwargs else {}
        self.queue = queue
        self.expr = "* * * * *"
        self._name: str | None = None
        self._description = ""
        self._filters: list[Callable[[datetime], bool]] = []
        self._overlap = False
        self._overlap_ttl = 3600.0
        self._on_one_server = False

    def cron(self, expr: str) -> Self:
        croniter = require_croniter()
        if not isinstance(expr, str) or not croniter.is_valid(expr.strip()):
            raise ValueError(f"Invalid cron expression: {expr!r}.")
        self.expr = expr.strip()
        return self

    def every_minute(self) -> Self:
        return self.cron("* * * * *")

    def every_five_minutes(self) -> Self:
        return self.cron("*/5 * * * *")

    def every_ten_minutes(self) -> Self:
        return self.cron("*/10 * * * *")

    def every_fifteen_minutes(self) -> Self:
        return self.cron("*/15 * * * *")

    def every_thirty_minutes(self) -> Self:
        return self.cron("*/30 * * * *")

    def hourly(self) -> Self:
        return self.cron("0 * * * *")

    def hourly_at(self, minute: int) -> Self:
        if isinstance(minute, bool) or not (0 <= int(minute) <= 59):
            raise ValueError(f"Minute must be between 0 and 59, got {minute!r}.")
        return self.cron(f"{int(minute)} * * * *")

    def daily(self) -> Self:
        return self.cron("0 0 * * *")

    def daily_at(self, time_str: str) -> Self:
        hour, minute = parse_hhmm(time_str)
        return self.cron(f"{minute} {hour} * * *")

    def weekly(self) -> Self:
        return self.cron("0 0 * * 0")

    def weekly_on(self, day: int | str, time_str: str = "00:00") -> Self:
        hour, minute = parse_hhmm(time_str)
        dow = normalize_day(day)
        return self.cron(f"{minute} {hour} * * {dow}")

    def monthly(self) -> Self:
        return self.cron("0 0 1 * *")

    def weekdays(self) -> Self:
        self._filters.append(lambda dt: dt.weekday() < 5)
        return self

    def weekends(self) -> Self:
        self._filters.append(lambda dt: dt.weekday() >= 5)
        return self

    def between(self, start: str, end: str) -> Self:
        sh, sm = parse_hhmm(start)
        eh, em = parse_hhmm(end)
        start_m = sh * 60 + sm
        end_m = eh * 60 + em

        def _in_window(dt: datetime) -> bool:
            cur = dt.hour * 60 + dt.minute
            if start_m <= end_m:
                return start_m <= cur <= end_m
            return cur >= start_m or cur <= end_m

        self._filters.append(_in_window)
        return self

    def when(self, pred: Callable[..., Any]) -> Self:
        self._filters.append(lambda dt: eval_predicate(pred, dt))
        return self

    def skip(self, pred: Callable[..., Any]) -> Self:
        self._filters.append(lambda dt: not eval_predicate(pred, dt))
        return self

    def without_overlapping(self, expires_after: float = 3600.0) -> Self:
        if isinstance(expires_after, bool) or not isinstance(expires_after, (int, float)):
            raise ValueError(f"expires_after must be positive and finite, got {expires_after!r}.")
        ttl = float(expires_after)
        if not math.isfinite(ttl) or ttl <= 0.0:
            raise ValueError(f"expires_after must be positive and finite, got {expires_after!r}.")
        self._overlap = True
        self._overlap_ttl = ttl
        return self

    def on_one_server(self) -> Self:
        self._on_one_server = True
        return self

    def name(self, label: str) -> Self:
        self._name = label.strip()
        return self

    def description(self, text: str) -> Self:
        self._description = text
        return self

    @property
    def description_text(self) -> str:
        return self._description

    @property
    def prevents_overlap(self) -> bool:
        return self._overlap or self._on_one_server

    def display_name(self) -> str:
        if self._name:
            return self._name
        if self.kind == "job":
            return job_name_of(self.target)
        if self.kind == "command":
            suffix = " ".join(str(a) for a in self.args)
            return f"command:{self.target} {suffix}".strip()
        return (
            getattr(self.target, "__qualname__", None)
            or getattr(self.target, "__name__", None)
            or type(self.target).__qualname__
        )

    def is_due(self, now: datetime) -> bool:
        croniter = require_croniter()
        if not croniter.match(self.expr, now):
            return False
        return all(check(now) for check in self._filters)

    def next_due(self, now: datetime) -> datetime:
        croniter = require_croniter()
        result: datetime = croniter(self.expr, now).get_next(datetime)
        return result


class Schedule:
    """Per-App registry of scheduled tasks executed sequentially inside isolated scopes."""

    def __init__(self) -> None:
        self._tasks: list[ScheduledTask] = []

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> ScheduledTask:
        task = ScheduledTask("call", fn, args=args, kwargs=kwargs)
        self._tasks.append(task)
        return task

    def job(self, job_or_factory: Any, *, queue: str | None = None) -> ScheduledTask:
        task = ScheduledTask("job", job_or_factory, queue=queue)
        self._tasks.append(task)
        return task

    def command(self, name: str, *args: str) -> ScheduledTask:
        task = ScheduledTask("command", name, args=args)
        self._tasks.append(task)
        return task

    @property
    def tasks(self) -> tuple[ScheduledTask, ...]:
        return self.events()

    def events(self) -> tuple[ScheduledTask, ...]:
        return tuple(self._tasks)

    def due_tasks(self, now: datetime) -> list[ScheduledTask]:
        return [task for task in self._tasks if task.is_due(now)]

    async def _invoke_task(self, app: Any, task: ScheduledTask) -> None:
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

    async def run_due(self, app: Any, *, now: datetime | None = None) -> list[str]:
        current = now if now is not None else app.clock.now()
        ran: list[str] = []
        for task in self.due_tasks(current):
            label = task.display_name()
            lock: Any = None
            acquired = False
            ok, lock = await acquire_schedule_guards(app, task, label, current)
            if not ok:
                continue
            acquired = lock is not None
            t0 = time.perf_counter()
            try:
                await app.events.dispatch(ScheduledTaskStarting(task=task))
                async with app.scope():
                    await self._invoke_task(app, task)
                duration_ms = (time.perf_counter() - t0) * 1000.0
                await app.events.dispatch(ScheduledTaskFinished(task=task, duration_ms=duration_ms))
                ran.append(label)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                duration_ms = (time.perf_counter() - t0) * 1000.0
                await app.events.dispatch(
                    ScheduledTaskFailed(task=task, error=exc, duration_ms=duration_ms)
                )
                await app.error_reporter.report(exc, phase="schedule", task=label)
            finally:
                if acquired and lock is not None:
                    await lock.release()
        return ran
