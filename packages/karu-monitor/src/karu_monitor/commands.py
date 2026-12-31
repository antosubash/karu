"""CLI commands for ``karu-monitor``."""

from __future__ import annotations

from datetime import timedelta

import click
from karu import require_app
from karu.console import ConsoleContext
from karu.dates import now

from karu_monitor.aggregates import prune_aggregates_before
from karu_monitor.recorder import recording_paused
from karu_monitor.settings import (
    MONITOR_AGGREGATE_DAYS,
    MONITOR_RECORDING,
    MONITOR_RETENTION_HOURS,
)
from karu_monitor.store import clear_all, prune_before

__all__ = [
    "ClearCommand",
    "PauseCommand",
    "PruneCommand",
    "ResumeCommand",
]


class PruneCommand:
    """Delete monitor entries and aggregates older than their configured retention windows."""

    name = "monitor:prune"
    description = "Delete monitor entries and aggregates older than their retention windows."
    params = (
        click.Option(
            ["--hours"],
            type=click.IntRange(1),
            default=None,
            help="Override retention window in hours (defaults to monitor.retention_hours).",
        ),
        click.Option(
            ["--aggregate-days"],
            type=click.IntRange(1),
            default=None,
            help="Override aggregate retention in days (defaults to monitor.aggregate_days).",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        raw_hours = c.params.get("hours")
        raw_agg_days = c.params.get("aggregate_days")
        with recording_paused():
            settings_mgr = require_app("karu_monitor").settings
            hours = (
                int(raw_hours)
                if raw_hours is not None
                else int(await settings_mgr.get(MONITOR_RETENTION_HOURS))
            )
            agg_days = (
                int(raw_agg_days)
                if raw_agg_days is not None
                else int(await settings_mgr.get(MONITOR_AGGREGATE_DAYS))
            )
        current_time = now()
        deleted = await prune_before(current_time - timedelta(hours=hours))
        deleted_agg = await prune_aggregates_before(current_time - timedelta(days=agg_days))
        c.info(
            f"Pruned {deleted} monitor entry(ies) older than {hours} hour(s) "
            f"and {deleted_agg} aggregate row(s) older than {agg_days} day(s)."
        )
        return 0


class ClearCommand:
    """Delete all stored monitor entries, tags, and aggregates."""

    name = "monitor:clear"
    description = "Delete all recorded monitor entries and aggregates."

    async def handle(self, c: ConsoleContext) -> int:
        deleted = await clear_all()
        c.info(f"Cleared {deleted} monitor entry(ies) and all aggregates.")
        return 0


class PauseCommand:
    """Pause monitor recording at runtime via ``karu.settings``."""

    name = "monitor:pause"
    description = "Pause recording new monitor entries."

    async def handle(self, c: ConsoleContext) -> int:
        with recording_paused():
            await require_app("karu_monitor").settings.set(MONITOR_RECORDING, False)
        c.info("Monitor recording paused.")
        return 0


class ResumeCommand:
    """Resume monitor recording at runtime via ``karu.settings``."""

    name = "monitor:resume"
    description = "Resume recording new monitor entries."

    async def handle(self, c: ConsoleContext) -> int:
        with recording_paused():
            await require_app("karu_monitor").settings.set(MONITOR_RECORDING, True)
        c.info("Monitor recording resumed.")
        return 0
