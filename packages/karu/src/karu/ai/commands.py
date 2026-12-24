"""Console command that deletes old AI conversations."""

from __future__ import annotations

from datetime import timedelta

from karu.console._args import flag_value
from karu.console.command import ConsoleContext

__all__ = ["AIPruneCommand"]


class AIPruneCommand:
    """Delete saved conversations that have not changed for a number of days."""

    name = "ai:prune"
    description = "Delete saved AI conversations that have not changed for --days days."
    usage = "ai:prune --days=90"

    async def handle(self, c: ConsoleContext) -> int:
        raw_days = flag_value(c.args, "--days")
        if raw_days is None:
            c.error("Pass --days, the age in days after which a conversation is deleted.")
            return 1
        try:
            older_than = timedelta(days=float(raw_days))
        except (ValueError, OverflowError):
            older_than = timedelta(-1)
        if older_than < timedelta(0):
            c.error(f"Invalid --days value: {raw_days!r}.")
            return 1
        if c.app is None:
            c.error("ai:prune needs an application.")
            return 1
        count = await c.app.ai.prune(older_than=older_than)
        c.info(f"Deleted {count} conversation(s).")
        return 0
