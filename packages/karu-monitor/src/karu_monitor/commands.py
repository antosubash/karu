"""CLI commands for ``karu-monitor``."""

from __future__ import annotations

from datetime import timedelta

import click
from karu import require_app
from karu.console import ConsoleContext
from karu.dates import now

from karu_monitor.recorder import recording_paused
from karu_monitor.settings import MONITOR_RECORDING, MONITOR_RETENTION_HOURS
from karu_monitor.store import clear_all, prune_before

__all__ = [
    "ClearCommand",
    "PauseCommand",
    "PruneCommand",
    "ResumeCommand",
]


class PruneCommand:
    """Delete monitor entries older than the configured retention window."""

    name = "monitor:prune"
    description = "Delete recorded monitor entries older than the retention window."
    params = (
        click.Option(
            ["--hours"],
            type=click.IntRange(1),
            default=None,
            help="Override retention window in hours (defaults to monitor.retention_hours).",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        raw_hours = c.params.get("hours")
        if raw_hours is not None:
            hours = int(raw_hours)
        else:
            with recording_paused():
                hours = int(await require_app("karu_monitor").settings.get(MONITOR_RETENTION_HOURS))
        cutoff = now() - timedelta(hours=hours)
        deleted = await prune_before(cutoff)
        c.info(f"Pruned {deleted} monitor entry(ies) older than {hours} hour(s).")
        return 0


class ClearCommand:
    """Delete all stored monitor entries."""

    name = "monitor:clear"
    description = "Delete all recorded monitor entries."

    async def handle(self, c: ConsoleContext) -> int:
        deleted = await clear_all()
        c.info(f"Cleared {deleted} monitor entry(ies).")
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
