"""Console commands for running, looping, and listing scheduled tasks."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
from typing import Any

import click
from rich.text import Text

from karu._boot_state_checks import warn_about_state
from karu._internal.json import encode_json_str
from karu._internal.protocols import Clock
from karu._internal.signals import stop_on_signals, wait_for_stop
from karu.console._click import ValueOption
from karu.console._reload import RELOAD_OPTION
from karu.console.command import ConsoleContext
from karu.log.scrubber import scrub_value
from karu.schedule._helpers import require_croniter

__all__ = [
    "ScheduleListCommand",
    "ScheduleRunCommand",
    "ScheduleWorkCommand",
]


def _print_report(c: ConsoleContext, report: Any) -> None:
    """Per-task lines: ``Running [name] ... DONE 12ms`` / ``FAIL`` / skipped."""
    for o in report.outcomes:
        if o.status == "skipped":
            line = Text.assemble(("SKIP", "yellow"), f" Skipping [{o.name}]: {o.reason}.")
        elif o.status == "done":
            line = Text.assemble(
                ("INFO", "green"), f" Running [{o.name}] ... ", ("DONE", "green"),
                f" {o.duration_ms:.0f}ms",
            )  # fmt: skip
        else:
            keys = c.app.options.log_secret_keys
            error = scrub_value(f"{type(o.error).__name__}: {o.error}", extra_secret_keys=keys)
            line = Text.assemble(
                ("ERROR", "red"), f" Running [{o.name}] ... ", ("FAIL", "red"),
                f" {o.duration_ms:.0f}ms ({error})",
            )  # fmt: skip
        c.console.print(line, soft_wrap=True)


async def _run_every_minute(
    clock: Clock, stop_event: asyncio.Event, run: Callable[[datetime], Coroutine[Any, Any, None]]
) -> None:
    """Start ``run`` at each minute until stopped, then wait for the runs still going.

    A run that lasts longer than a minute must not delay or skip the tasks of the next one.
    """
    async with asyncio.TaskGroup() as runs:
        minute = clock.now()
        while True:
            now = clock.now()
            # A timer can fire a moment early, and that minute must not run twice. A larger
            # difference means that the clock was set back, so follow it.
            started = minute if timedelta() < minute - now < timedelta(minutes=1) else now
            minute = started.replace(second=0, microsecond=0) + timedelta(minutes=1)
            if await wait_for_stop(stop_event, delay=(minute - now).total_seconds()):
                return
            now = clock.now()
            if now - minute >= timedelta(minutes=1):  # the machine was asleep
                minute = now.replace(second=0, microsecond=0)
            runs.create_task(run(minute))


class ScheduleRunCommand:
    """Evaluate and execute all currently due scheduled tasks once."""

    name = "schedule:run"
    production_worker = True  # see Console.execute
    description = "Run all due scheduled tasks once (exits 1 if any task failed)."

    async def handle(self, c: ConsoleContext) -> int:
        c.require_app()
        for problem in c.app.schedule.unknown_targets(c.app):
            c.warning(problem)
        try:
            report = await c.app.schedule.run_due_report(c.app, printed=True)
        except RuntimeError as exc:
            c.error(str(exc))
            return 1
        if not report.outcomes:
            c.info("No scheduled commands are ready to run.")
            return 0
        _print_report(c, report)
        if report.failed:
            c.error(f"{len(report.failed)} scheduled task(s) failed.")
            return 1
        return 0


def _positive_seconds(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(raw)
    return value


class ScheduleWorkCommand:
    """Run the scheduler continuously on minute boundaries (or --interval=<sec>)."""

    name = "schedule:work"
    description = "Run the scheduler loop until stopped."
    params = (
        ValueOption(
            ["--interval"],
            type=_positive_seconds,
            metavar="SECONDS",
            help="Check this often, instead of once at the start of every minute.",
        ),
        click.Option(["--quiet"], is_flag=True, help="Don't print a line for each task."),
        RELOAD_OPTION,
    )
    with_ticks = True
    tick_process = "schedule"

    async def handle(self, c: ConsoleContext) -> int:
        c.require_app()
        interval: float | None = c.params["interval"]
        quiet = c.params["quiet"]
        try:
            require_croniter()
        except RuntimeError as exc:
            c.error(str(exc))
            return 1
        if problems := c.app.schedule.unknown_targets(c.app):
            for problem in problems:
                c.error(problem)
            return 1
        await warn_about_state(c.app)
        stop_event: asyncio.Event = c.app.stop_event
        c.info("Running scheduled tasks. Press Ctrl+C (or send SIGTERM) to stop.")

        async def _run(now: datetime) -> None:
            report = await c.app.schedule.run_due_report(c.app, now=now, printed=not quiet)
            if not quiet:
                _print_report(c, report)

        with stop_on_signals(stop_event):
            if interval is None:
                await _run_every_minute(c.app.clock, stop_event, _run)
            else:
                while not await wait_for_stop(stop_event, delay=interval):
                    await _run(c.app.clock.now())
        c.info("Scheduler stopped.")
        return 0


class ScheduleListCommand:
    """Print registered scheduled tasks and their next due timestamp."""

    name = "schedule:list"
    with_startup_hooks = False
    description = "List all registered scheduled tasks."
    params = (click.Option(["--json"], is_flag=True, help="Print JSON."),)

    async def handle(self, c: ConsoleContext) -> int:
        c.require_app()
        if problems := c.app.schedule.unknown_targets(c.app):
            for problem in problems:
                c.error(problem)
            return 1
        now = c.app.clock.now()
        tasks = c.app.schedule.events()
        try:
            records = [
                (
                    task.expr,
                    task.display_name(),
                    due.isoformat() if (due := task.next_due(now)) else None,
                    ",".join(task.guard_labels),
                    task.description_text,
                    task.filter_labels,
                    str(task.tz),
                )
                for task in tasks
            ]
        except RuntimeError as exc:
            c.error(str(exc))
            return 1
        if c.params["json"]:
            items = [
                {
                    "cron": expr,
                    "name": name,
                    "next_due": next_due,
                    "overlap": overlap or "-",
                    "description": desc or "-",
                    "filters": list(filters),
                    "without_overlapping": "no-overlap" in overlap,
                    "on_one_server": "one-server" in overlap,
                    "timezone": tz,
                }
                for expr, name, next_due, overlap, desc, filters, tz in records
            ]
            c.echo_raw(encode_json_str(items))
            return 0
        rows = [
            (
                expr,
                name,
                next_due or "never",
                overlap or "—",
                ",".join(filters) if filters else "—",
                desc or "—",
            )
            for expr, name, next_due, overlap, desc, filters, _tz in records
        ]
        c.table(
            ("Cron", "Name", "Next Due", "Overlap", "Filters", "Description"),
            rows,
            title="Scheduled Tasks",
            no_wrap_columns=("Cron", "Name", "Next Due", "Overlap", "Filters"),
        )
        return 0
