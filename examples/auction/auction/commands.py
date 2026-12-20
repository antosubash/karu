"""Console commands: ``auction:close-expired`` and ``auction:stats``."""

from __future__ import annotations

from auction.models import CLOSED, OPEN
from auction.services.closing import close_expired, node_id
from karu import db
from karu.console.command import ConsoleContext


class CloseExpiredCommand:
    """Close expired auctions right now (no ``on_one_server`` guard — relies on row locks)."""

    name = "auction:close-expired"
    description = "Close every auction whose end time has passed."
    usage = "auction:close-expired"

    async def handle(self, c: ConsoleContext) -> int:
        closed = await close_expired()
        c.info(f"[{node_id()}] closed {len(closed)} auction(s): {closed}")
        return 0


class StatsCommand:
    name = "auction:stats"
    description = "Print auction/bid counters."
    usage = "auction:stats"

    async def handle(self, c: ConsoleContext) -> int:
        rows = [
            ("open auctions", await db.table("auctions").where("status", OPEN).count()),
            ("closed auctions", await db.table("auctions").where("status", CLOSED).count()),
            ("bids", await db.table("bids").count()),
        ]
        c.table(["metric", "value"], [[k, str(v)] for k, v in rows])
        return 0
