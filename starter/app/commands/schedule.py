"""The task schedule for the Karu starter application, run by `python main.py schedule:work`."""

from __future__ import annotations

from karu.schedule import Schedule


def register(schedule: Schedule) -> None:
    """Point entries at a command, job or plain function (needs `karu[schedule]`).

    Example: ``schedule.command("inspire").hourly()``
    """
    # The admin panel's history of changes grows until something deletes its old entries.
    schedule.command("admin:prune-history", "--days=365").daily()
