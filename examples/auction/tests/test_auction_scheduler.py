"""Scheduler: closing expired auctions, on_one_server election, without_overlapping."""

from __future__ import annotations

from datetime import timedelta

from auction.schedule import CLOSE_TASK, INVOCATIONS_KEY
from auction_testkit import new_auction, signup
from karu.schedule._helpers import lock_key_for
from karu.testing import TestClient


async def test_schedule_list_shows_both_tasks(client: TestClient) -> None:
    res = await client.command().run("schedule:list")
    assert res.exit_code == 0
    assert CLOSE_TASK in res.output and "auction.refresh-stats" in res.output
    assert "no-overlap" in res.output


async def test_schedule_run_closes_only_expired_auctions(client: TestClient) -> None:
    seller, alice = await signup(client, "Sally Seller"), await signup(client, "Alice")
    soon = (await new_auction(client, seller, minutes=10))["id"]
    later = (await new_auction(client, seller, minutes=120))["id"]
    (
        await client.post_json(
            f"/api/auctions/{soon}/bids", {"amount": 1500}, headers=alice.headers
        )
    ).assert_created()
    client.travel(timedelta(minutes=11))  # date.now() is the scheduler clock too
    res = await client.command().run("schedule:run")
    assert CLOSE_TASK in res.output
    rows = {r["id"]: r for r in await client.app.db.table("auctions").get()}
    assert rows[soon]["status"] == "closed" and rows[soon]["winner_id"] == alice.id
    assert rows[soon]["closed_by"]  # host:pid audit trail
    assert rows[later]["status"] == "open"


async def test_on_one_server_runs_once_per_minute_slot(client: TestClient) -> None:
    app = client.app
    now = app.clock.now()
    assert CLOSE_TASK in await app.schedule.run_due(app, now=now)
    # a second scheduler process in the same minute slot loses the election...
    assert CLOSE_TASK not in await app.schedule.run_due(app, now=now)
    assert await app.cache.get(INVOCATIONS_KEY) == 1
    # ...but the next minute slot is eligible again
    assert CLOSE_TASK in await app.schedule.run_due(app, now=now + timedelta(minutes=1))
    assert await app.cache.get(INVOCATIONS_KEY) == 2


async def test_without_overlapping_skips_while_lock_is_held(client: TestClient) -> None:
    app = client.app
    clock_now = app.clock.now()
    now = clock_now.replace(minute=clock_now.minute // 5 * 5, second=0, microsecond=0)  # */5 slot
    held = app.cache.lock(lock_key_for("auction.refresh-stats"), seconds=60)
    assert await held.acquire()
    assert "auction.refresh-stats" not in await app.schedule.run_due(app, now=now)
    assert await app.cache.get("auction:stats:open") is None
    await held.release()
    assert "auction.refresh-stats" in await app.schedule.run_due(app, now=now)
    assert await app.cache.get("auction:stats:open") == 0


async def test_close_command_is_idempotent_without_the_scheduler(client: TestClient) -> None:
    seller = await signup(client, "Sally Seller")
    await new_auction(client, seller, minutes=5)
    client.travel(timedelta(minutes=6))
    first = await client.command().run("auction:close-expired")
    assert "closed 1 auction" in first.output
    second = await client.command().run("auction:close-expired")
    assert "closed 0 auction" in second.output
    stats = await client.command().run("auction:stats")
    assert "closed auctions" in stats.output
