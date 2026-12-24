"""Console command that deletes old AI conversations."""

from __future__ import annotations

import click

from karu.console._click import Duration
from karu.console.command import ConsoleContext

__all__ = ["AIPruneCommand"]


class AIPruneCommand:
    """Delete saved conversations that have not changed for a number of days."""

    name = "ai:prune"
    description = "Delete saved AI conversations that have not changed for a number of days."
    params = (
        click.Option(
            ["--days", "older_than"],
            type=Duration("days"),
            required=True,
            metavar="DAYS",
            help="Delete conversations that have not changed for this long.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("ai:prune needs an application.")
            return 1
        count = await c.app.ai.prune(older_than=c.params["older_than"])
        c.info(f"Deleted {count} conversation(s).")
        return 0
