"""Console commands for running, looping, and listing scheduled tasks."""

from __future__ import annotations

import asyncio
import math
from typing import Any

from rich.text import Text

from karu._internal.json import encode_json_str
from karu._internal.protocols import Clock
from karu._internal.signals import stop_on_signals
from karu.console._args import flag_value, has_flag
from karu.console.command import ConsoleContext

__all__ = [
    "ScheduleListCommand",
    "ScheduleRunCommand",
    "ScheduleWorkCommand",
]


def _seconds_until_next_minute(app_clock: Clock) -> float:
    now = app_clock.now()
    elapsed = float(now.second) + float(now.microsecond) / 1_000_000.0
    remaining = 60.0 - elapsed
    return remaining if remaining > 0.0 else 60.0


async def _wait_or_stop(stop_event: asyncio.Event, delay: float) -> bool:
    if stop_event.is_set():
        return True
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay)
        return True
    except TimeoutError:
        return False


def _print_report(c: ConsoleContext, report: Any) -> None:
    """Laravel-style per-task lines: ``Running [name] ... DONE 12ms`` / ``FAIL`` / skipped."""
    for o in report.outcomes:
        if o.status == "skipped":
            line = Text.assemble(("SKIP", "yellow"), f" Skipping [{o.name}]: {o.reason}.")
        elif o.status == "done":
            line = Text.assemble(
                ("INFO", "green"), f" Running [{o.name}] ... ", ("DONE", "green"),
                f" {o.duration_ms:.0f}ms",
            )  # fmt: skip
        else:
            line = Text.assemble(
                ("ERROR", "red"), f" Running [{o.name}] ... ", ("FAIL", "red"),
                f" {o.duration_ms:.0f}ms ({type(o.error).__name__}: {o.error})",
            )  # fmt: skip
        c.console.print(line, soft_wrap=True)


class ScheduleRunCommand:
    """Evaluate and execute all currently due scheduled tasks once."""

    name = "schedule:run"
    description = "Run all due scheduled tasks once (exits 1 if any task failed)."
    usage = "schedule:run"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("schedule:run requires an application instance.")
            return 1
        try:
            report = await c.app.schedule.run_due_report(c.app)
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


class ScheduleWorkCommand:
    """Run the scheduler continuously on minute boundaries (or --interval=<sec>)."""

    name = "schedule:work"
    description = "Run the scheduler loop until stopped."
    usage = "schedule:work [--interval=<sec>] [--quiet]"
    with_ticks = True
    tick_process = "schedule"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("schedule:work requires an application instance.")
            return 1
        interval_raw = flag_value(c.args, "--interval") or c.options.get("interval")
        interval: float | None = None
        if interval_raw is not None:
            try:
                parsed = float(interval_raw)
            except (TypeError, ValueError):
                c.error(f"Invalid --interval value: {interval_raw!r}")
                return 1
            if not math.isfinite(parsed) or parsed <= 0.0:
                c.error("--interval must be a positive finite number.")
                return 1
            interval = parsed

        quiet = bool(c.options.get("quiet")) or has_flag(c.args, "--quiet")
        stop_event: asyncio.Event = c.app.stop_event
        c.info("Running scheduled tasks. Press Ctrl+C (or send SIGTERM) to stop.")
        with stop_on_signals(stop_event):
            while not stop_event.is_set():
                delay = (
                    interval if interval is not None else _seconds_until_next_minute(c.app.clock)
                )
                if await _wait_or_stop(stop_event, delay):
                    break
                try:
                    report = await c.app.schedule.run_due_report(c.app)
                except RuntimeError as exc:
                    c.error(str(exc))
                    return 1
                if not quiet:
                    _print_report(c, report)
        c.info("Scheduler stopped.")
        return 0


class ScheduleListCommand:
    """Print registered scheduled tasks and their next due timestamp."""

    name = "schedule:list"
    with_startup_hooks = False
    description = "List all registered scheduled tasks."
    usage = "schedule:list [--json]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("schedule:list requires an application instance.")
            return 1
        now = c.app.clock.now()
        tasks = c.app.schedule.events()
        try:
            records = [
                (
                    task.expr,
                    task.display_name(),
                    task.next_due(now).isoformat(),
                    ",".join(task.guard_labels) or "-",
                    task.description_text or "-",
                    task.filter_labels,
                    str(task.tz),
                )
                for task in tasks
            ]
        except RuntimeError as exc:
            c.error(str(exc))
            return 1
        if c.options.get("json") or has_flag(c.args, "--json"):
            items = [
                {
                    "cron": expr,
                    "name": name,
                    "next_due": next_due,
                    "overlap": overlap,
                    "description": desc,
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
            (expr, name, next_due, overlap, ",".join(filters) if filters else "—", desc)
            for expr, name, next_due, overlap, desc, filters, _tz in records
        ]
        c.table(
            ("Cron", "Name", "Next Due", "Overlap", "Filters", "Description"),
            rows,
            title="Scheduled Tasks",
            no_wrap_columns=("Cron", "Name", "Next Due", "Overlap", "Filters"),
        )
        return 0
