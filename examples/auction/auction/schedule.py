"""Scheduler definition: closing expired auctions exactly once across all schedulers."""

from __future__ import annotations

from auction.models import OPEN
from auction.services.closing import close_expired
from karu import db, require_app
from karu.schedule import Schedule

CLOSE_TASK = "auction.close-expired"
INVOCATIONS_KEY = "auction:schedule:invocations"


async def close_expired_task() -> None:
    """Scheduled body. ``on_one_server`` guarantees one process runs it per minute slot."""
    app = require_app("auction.schedule")
    await app.cache.increment(INVOCATIONS_KEY)
    await close_expired()


async def refresh_stats() -> None:
    """Cache a small dashboard aggregate (guarded by ``without_overlapping`` only)."""
    app = require_app("auction.schedule")
    open_count = await db.table("auctions").where("status", OPEN).count()
    await app.cache.put("auction:stats:open", open_count, ttl=600.0)


def define_schedule(s: Schedule) -> None:
    s.call(close_expired_task).every_minute().on_one_server().without_overlapping(
        expires_after=120.0
    ).name(CLOSE_TASK).description("Close auctions whose end time has passed")
    s.call(refresh_stats).every_five_minutes().without_overlapping(expires_after=300.0).name(
        "auction.refresh-stats"
    )
