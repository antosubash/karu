"""The `inspire` console command."""

from __future__ import annotations

from karu.console import ConsoleContext
from karu.inspiring import quote


class Inspire:
    """Print an inspiring quote."""

    name = "inspire"
    description = "Display an inspiring quote."
    usage = "inspire"

    async def handle(self, c: ConsoleContext) -> int:
        c.info(quote())
        return 0
