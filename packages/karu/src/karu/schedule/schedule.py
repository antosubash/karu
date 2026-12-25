"""Cron-based task scheduler with lazy croniter import and cache-backed overlap locks."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, tzinfo
from typing import Any, Literal, Self

from karu._internal.callables import callable_name
from karu._internal.checks import positive_seconds
from karu._internal.signals import keep_signal_handlers
from karu.dates._tz import resolve_timezone
from karu.queue.job import job_name_of
from karu.schedule._events import (
    ScheduledTaskFailed,
    ScheduledTaskFinished,
    ScheduledTaskSkipped,
    ScheduledTaskStarting,
    ScheduleRunReport,
    TaskOutcome,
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
    "TaskOutcome",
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
        self._filters: list[tuple[str, Callable[[datetime], Any]]] = []
        self._overlap = False
        self._overlap_ttl = 3600.0
        self._running = False
        self._in_thread = False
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
        """Run only when ``pred()`` or ``pred(now)``, which may be async, is true."""
        self._filters.append(("when", pred))
        return self

    def skip(self, pred: Callable[..., Any]) -> Self:
        """Don't run when ``pred()`` or ``pred(now)``, which may be async, is true."""

        async def _allows(now: datetime) -> bool:
            return not await eval_predicate(pred, now)

        self._filters.append(("skip", _allows))
        return self

    def without_overlapping(self, expires_after: float = 3600.0) -> Self:
        """Skip a run while the previous one is still going.

        ``expires_after`` releases the lock of a process that died. Set it longer than the task
        takes, or another process may start the task a second time.
        """
        self._overlap_ttl = positive_seconds("expires_after", expires_after)
        self._overlap = True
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

    @property
    def is_named(self) -> bool:
        return bool(self._name)

    def display_name(self) -> str:
        if self._name:
            return self._name
        if self.kind == "job":
            return job_name_of(self.target)
        if self.kind == "command":
            suffix = " ".join(str(a) for a in self.args)
            return f"command:{self.target} {suffix}".strip()
        return callable_name(self.target)

    def _local(self, now: datetime) -> datetime:
        aware = now.replace(tzinfo=UTC) if now.tzinfo is None else now
        return aware.astimezone(self._tz)

    async def is_due(self, now: datetime) -> bool:
        local = self._local(now)
        if not require_croniter().match(self.expr, local):
            return False
        for _, check in self._filters:
            if not await eval_predicate(check, local):
                return False
        return True

    def next_due(self, now: datetime) -> datetime | None:
        """Next run time, as an aware datetime in the task's timezone.

        None for a date that never comes, such as 30 February.
        """
        croniter = require_croniter()
        from croniter import CroniterBadDateError

        try:
            result: datetime = croniter(self.expr, self._local(now)).get_next(datetime)
        except CroniterBadDateError:
            return None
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

    def _keyed_tasks(self) -> list[tuple[str, ScheduledTask]]:
        """Pair each task with the key of its cache guards.

        Tasks without a ``name()`` may share a label, such as one function with other arguments.
        They are counted, because their arguments may not look the same on every server.
        """
        seen: Counter[str] = Counter()
        keyed: list[tuple[str, ScheduledTask]] = []
        for task in self._tasks:
            label = task.display_name()
            if not task.is_named and seen[label]:
                keyed.append((f"{label}#{seen[label] + 1}", task))
            else:
                keyed.append((label, task))
            seen[label] += 1
        return keyed

    def unknown_targets(self, app: Any) -> list[str]:
        """Say which scheduled commands and jobs don't exist, and so would fail when due."""
        from karu.console._click import unknown_command_message
        from karu.console.runner import Console

        commands = Console(app=app, commands=app.commands).commands
        problems: list[str] = []
        for task in self._tasks:
            if task.kind == "command" and str(task.target) not in commands:
                problems.append(unknown_command_message(str(task.target), commands))
            # A factory has no ``handle``: what it builds is only known when it runs.
            elif (
                task.kind == "job"
                and hasattr(task.target, "handle")
                and not app.queue.registry.knows(task.target)
            ):
                problems.append(
                    f"Unknown job: {job_name_of(task.target)}. Add it to the app's jobs."
                )
        return problems

    def key_of(self, task: ScheduledTask) -> str:
        """Return what tells the task apart from the others, the same in every process.

        This is its ``name()``, so tasks that share one can't be told apart. Without a name it is
        its ``display_name()``, with a number after it if an earlier task has the same.
        """
        for key, known in self._keyed_tasks():
            if known is task:
                return key
        raise ValueError(f"{task.display_name()!r} isn't a task of this schedule.")

    async def run_task(self, app: Any, task: ScheduledTask) -> TaskOutcome:
        """Run one of the tasks now, whether or not it is due, and return how it went.

        ``when()``, ``between()`` and ``on_one_server()`` say when and where the schedule runs it,
        so they don't count here. ``without_overlapping()`` does: the outcome is then ``skipped``.
        """
        from karu.schedule import _runner

        with keep_signal_handlers():
            return await _runner.run_by_hand(app, task, self.key_of(task))

    async def run_due_report(
        self, app: Any, *, now: datetime | None = None, printed: bool = False
    ) -> ScheduleRunReport:
        """Run every due task; the report lists each as done, failed, or skipped (+ reason).

        Pass ``printed=True`` if you show the report: its runs are then logged at debug only.
        """
        from karu.schedule._runner import run_due_tasks

        current = now if now is not None else app.clock.now()
        return await run_due_tasks(app, self._keyed_tasks(), current, printed=printed)

    async def run_due(self, app: Any, *, now: datetime | None = None) -> list[str]:
        """Run every due task and return the names that completed successfully."""
        return (await self.run_due_report(app, now=now)).ran
