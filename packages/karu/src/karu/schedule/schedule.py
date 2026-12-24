"""Cron-based task scheduler with lazy croniter import and cache-backed overlap locks."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, datetime, tzinfo
from typing import Any, Literal, Self

from karu.dates._tz import resolve_timezone
from karu.queue.job import job_name_of
from karu.schedule._events import (
    ScheduledTaskFailed,
    ScheduledTaskFinished,
    ScheduledTaskSkipped,
    ScheduledTaskStarting,
    ScheduleRunReport,
)
from karu.schedule._helpers import (
    between_window,
    eval_predicate,
    normalize_day,
    parse_hhmm,
    require_croniter,
)

__all__ = [
    "Schedule",
    "ScheduleRunReport",
    "ScheduledTask",
    "ScheduledTaskFailed",
    "ScheduledTaskFinished",
    "ScheduledTaskSkipped",
    "ScheduledTaskStarting",
]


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
        timezone: tzinfo | None = None,
    ) -> None:
        self.kind = kind
        self.target = target
        self.args = args
        self.kwargs: dict[str, Any] = dict(kwargs) if kwargs else {}
        self.queue = queue
        self.expr = "* * * * *"
        self._name: str | None = None
        self._description = ""
        self._filters: list[tuple[str, Callable[[datetime], bool]]] = []
        self._overlap = False
        self._overlap_ttl = 3600.0
        self._on_one_server = False
        self._tz: tzinfo = timezone if timezone is not None else UTC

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
        self._filters.append(("weekdays", lambda dt: dt.weekday() < 5))
        return self

    def weekends(self) -> Self:
        self._filters.append(("weekends", lambda dt: dt.weekday() >= 5))
        return self

    def between(self, start: str, end: str) -> Self:
        self._filters.append((f"between({start}-{end})", between_window(start, end)))
        return self

    def when(self, pred: Callable[..., Any]) -> Self:
        self._filters.append(("when", lambda dt: eval_predicate(pred, dt)))
        return self

    def skip(self, pred: Callable[..., Any]) -> Self:
        self._filters.append(("skip", lambda dt: not eval_predicate(pred, dt)))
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

    def timezone(self, tz: str | tzinfo) -> Self:
        """Evaluate cron times and filters in ``tz`` (default: the app's ``APP_TIMEZONE``)."""
        self._tz = resolve_timezone(tz)
        return self

    @property
    def tz(self) -> tzinfo:
        return self._tz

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

    @property
    def guard_labels(self) -> tuple[str, ...]:
        """``no-overlap`` (without_overlapping) and/or ``one-server`` (on_one_server)."""
        return tuple(
            label
            for label, on in (("no-overlap", self._overlap), ("one-server", self._on_one_server))
            if on
        )

    @property
    def filter_labels(self) -> tuple[str, ...]:
        return tuple(label for label, _ in self._filters)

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

    def _local(self, now: datetime) -> datetime:
        aware = now.replace(tzinfo=UTC) if now.tzinfo is None else now
        return aware.astimezone(self._tz)

    def is_due(self, now: datetime) -> bool:
        croniter = require_croniter()
        local = self._local(now)
        if not croniter.match(self.expr, local):
            return False
        return all(check(local) for _, check in self._filters)

    def next_due(self, now: datetime) -> datetime:
        """Next run time, as an aware datetime in the task's timezone."""
        croniter = require_croniter()
        result: datetime = croniter(self.expr, self._local(now)).get_next(datetime)
        return result


class Schedule:
    """Per-App registry of scheduled tasks executed sequentially inside isolated scopes.

    ``timezone`` (default ``APP_TIMEZONE`` when built by the App) is the default for every
    task; override per task with ``.timezone("Europe/London")``.
    """

    def __init__(self, timezone: str | tzinfo | None = None) -> None:
        self._tasks: list[ScheduledTask] = []
        self._tz: tzinfo = UTC if timezone is None else resolve_timezone(timezone)

    def _add(self, task: ScheduledTask) -> ScheduledTask:
        self._tasks.append(task)
        return task

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> ScheduledTask:
        return self._add(ScheduledTask("call", fn, args=args, kwargs=kwargs, timezone=self._tz))

    def job(self, job_or_factory: Any, *, queue: str | None = None) -> ScheduledTask:
        return self._add(ScheduledTask("job", job_or_factory, queue=queue, timezone=self._tz))

    def command(self, name: str, *args: str) -> ScheduledTask:
        return self._add(ScheduledTask("command", name, args=args, timezone=self._tz))

    @property
    def tasks(self) -> tuple[ScheduledTask, ...]:
        return self.events()

    def events(self) -> tuple[ScheduledTask, ...]:
        return tuple(self._tasks)

    def due_tasks(self, now: datetime) -> list[ScheduledTask]:
        return [task for task in self._tasks if task.is_due(now)]

    async def run_due_report(self, app: Any, *, now: datetime | None = None) -> ScheduleRunReport:
        """Run every due task; the report lists each as done, failed, or skipped (+ reason)."""
        from karu.schedule._runner import run_due_tasks

        current = now if now is not None else app.clock.now()
        return await run_due_tasks(app, self.due_tasks(current), current)

    async def run_due(self, app: Any, *, now: datetime | None = None) -> list[str]:
        """Run every due task and return the names that completed successfully."""
        return (await self.run_due_report(app, now=now)).ran
