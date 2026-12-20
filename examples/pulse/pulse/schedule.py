"""``schedule:run`` definitions (run from cron once a minute on any number of hosts)."""

from __future__ import annotations

from karu.schedule import Schedule
from pulse.ticks import rollup_work

__all__ = ["define_schedule", "rollup_day", "rollup_recent"]


async def rollup_recent() -> None:
    await rollup_work(15)


async def rollup_day() -> None:
    await rollup_work(24 * 60)


def define_schedule(s: Schedule) -> None:
    # on_one_server => one host per minute (cache lock); without_overlapping => no re-entry.
    s.call(rollup_recent).every_minute().name(
        "pulse:rollup-recent"
    ).on_one_server().without_overlapping(expires_after=120.0).description(
        "Recompute rollups for the last 15 minutes and evaluate alert rules"
    )
    s.call(rollup_day).hourly_at(5).name(
        "pulse:rollup-backfill"
    ).on_one_server().without_overlapping(expires_after=900.0).description(
        "Backfill late-arriving events (24h window)"
    )
    s.command("pulse:prune").daily_at("03:10").name("pulse:prune").on_one_server()
