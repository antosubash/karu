"""In-process periodic rollups feeding the live SSE hub (``karu.task.Tick``)."""

from __future__ import annotations

from karu import date, db, log
from karu.task import Tick
from pulse.alerts import evaluate_rules
from pulse.hub import LiveHub
from pulse.rollups import minute_floor, recompute, rollup_view
from pulse.runtime import current_app
from pulse.settings import PulseSettings

__all__ = ["ROLLUP_LOCK", "publish_changes", "rollup_tick", "rollup_work", "rollups_tick"]

ROLLUP_LOCK = "pulse:rollup"
CLAIM_KEY = "rollup-tick-claim"


async def rollup_work(minutes: int) -> int:
    """Recompute + evaluate under the shared rollup lock; returns rows recomputed."""
    app = current_app()
    since = date.add_minutes(date.now(), -minutes)
    async with app.cache.lock(ROLLUP_LOCK, seconds=30.0):
        rows = await recompute(since)
        await evaluate_rules()
        await app.cache.increment("rollup:runs")  # observable by tests: runs across processes
    return len(rows)


async def publish_changes(minutes: int) -> int:
    """Publish rollup rows whose aggregate changed since this process last saw them."""
    app = current_app()
    hub = app.services_of(LiveHub)
    since = minute_floor(date.add_minutes(date.now(), -minutes))
    rows = await db.table("rollups").where("bucket", ">=", since).order_by("bucket", "asc").get()
    published = 0
    for row in rows:
        view = rollup_view(row)
        if hub.changed(view["metric"], view["bucket"], view["count"], view["sum"]):
            hub.publish(view)
            published += 1
    return published


async def rollup_tick(*, force: bool = False) -> None:
    """One tick: one process per interval wins the claim and writes; all processes publish."""
    app = current_app()
    settings = app.services_of(PulseSettings)
    claimed = force or await app.cache.add(CLAIM_KEY, 1, settings.rollup_interval * 0.9)
    if claimed:
        count = await rollup_work(settings.rollup_lookback_minutes)
        log.info("rollup.tick", recomputed=count)
    await publish_changes(settings.rollup_lookback_minutes)


def rollups_tick(settings: PulseSettings) -> Tick:
    return Tick(name="pulse.rollups", interval=settings.rollup_interval, fn=rollup_tick)
