"""Console command that deletes old AI conversations."""

from __future__ import annotations

from karu.console._args import duration_flag
from karu.console.command import ConsoleContext

__all__ = ["AIPruneCommand"]


class AIPruneCommand:
    """Delete saved conversations that have not changed for a number of days."""

    name = "ai:prune"
    description = "Delete saved AI conversations that have not changed for --days days."
    usage = "ai:prune --days=90"

    async def handle(self, c: ConsoleContext) -> int:
        try:
            older_than = duration_flag(c.args, "--days", "days")
        except ValueError as exc:
            c.error(str(exc))
            return 1
        if older_than is None:
            c.error("Pass --days, the age in days after which a conversation is deleted.")
            return 1
        if c.app is None:
            c.error("ai:prune needs an application.")
            return 1
        count = await c.app.ai.prune(older_than=older_than)
        c.info(f"Deleted {count} conversation(s).")
        return 0
