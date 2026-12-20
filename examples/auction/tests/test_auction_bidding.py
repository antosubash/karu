"""Bid placement rules: increments, policies, anti-sniping, rate limit, in-process contention."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

from auction_testkit import build_client, new_auction, signup
from karu import StartupError
from karu.testing import TestClient


async def test_bid_happy_path_and_minimum_increment(client: TestClient) -> None:
    seller, alice, bob = [await signup(client, n) for n in ("Sally Seller", "Alice", "Bob")]
    auction = await new_auction(client, seller, start=1000)
    aid = auction["id"]

    low = await client.post_json(
        f"/api/auctions/{aid}/bids", {"amount": 999}, headers=alice.headers
    )
    low.assert_status(422)
    assert low.json()["code"] == "too_low"
    assert low.json()["minimum"] == 1000

    ok = await client.post_json(
        f"/api/auctions/{aid}/bids", {"amount": 1000}, headers=alice.headers
    )
    ok.assert_created()
    assert ok.json()["auction"]["current_price_display"] == "$10.00"
    assert ok.json()["auction"]["minimum_next_bid"] == 1100  # current + min_increment

    # increment enforced: 1050 < 1100
    (
        await client.post_json(f"/api/auctions/{aid}/bids", {"amount": 1050}, headers=bob.headers)
    ).assert_status(422)
    (
        await client.post_json(f"/api/auctions/{aid}/bids", {"amount": 1100}, headers=bob.headers)
    ).assert_created()

    shown = (await client.get(f"/api/auctions/{aid}")).json()
    assert shown["highest_bidder_id"] == bob.id and shown["bid_count"] == 2
    assert shown["top_bid"]["amount"] == 1100  # HasOneOfMany(order_by amount desc)
    listing = (await client.get(f"/api/auctions/{aid}/bids")).json()
    assert [b["amount"] for b in listing["items"]] == [1100, 1000]


async def test_bid_policies_and_validation(client: TestClient) -> None:
    seller, alice = await signup(client, "Sally Seller"), await signup(client, "Alice")
    aid = (await new_auction(client, seller))["id"]
    url = f"/api/auctions/{aid}/bids"

    own = await client.post_json(url, {"amount": 5000}, headers=seller.headers)
    own.assert_forbidden()
    assert own.json()["code"] == "not_allowed"
    (await client.post_json(url, {"amount": 5000})).assert_unauthorized()
    (await client.post_json(url, {"amount": 0}, headers=alice.headers)).assert_status(422)
    (await client.post_json(url, {"amount": "lots"}, headers=alice.headers)).assert_status(422)
    (
        await client.post_json("/api/auctions/9999/bids", {"amount": 5000}, headers=alice.headers)
    ).assert_not_found()

    # closed auctions refuse bids
    (await client.post(f"/api/auctions/{aid}/close", headers=seller.headers)).assert_ok()
    late = await client.post_json(url, {"amount": 5000}, headers=alice.headers)
    late.assert_forbidden()
    assert "not open" in late.json()["error"]


async def test_expiry_uses_the_controllable_clock(client: TestClient) -> None:
    seller, alice = await signup(client, "Sally Seller"), await signup(client, "Alice")
    aid = (await new_auction(client, seller, minutes=10))["id"]
    client.travel(timedelta(minutes=11))  # TestClient clock is frozen; this moves date.now()
    res = await client.post_json(
        f"/api/auctions/{aid}/bids", {"amount": 5000}, headers=alice.headers
    )
    res.assert_forbidden()
    assert "ended" in res.json()["error"]


async def test_anti_sniping_extends_end_time(client: TestClient) -> None:
    seller, alice = await signup(client, "Sally Seller"), await signup(client, "Alice")
    auction = await new_auction(client, seller, minutes=5)
    client.travel(timedelta(minutes=4, seconds=45))  # inside the 30s snipe window
    res = await client.post_json(
        f"/api/auctions/{auction['id']}/bids", {"amount": 2000}, headers=alice.headers
    )
    res.assert_created()
    assert res.json()["extended"] is True
    assert res.json()["auction"]["ends_at"] > auction["ends_at"]


async def test_per_bidder_rate_limit(make_client) -> None:  # type: ignore[no-untyped-def]
    async with make_client(AUCTION_BID_RATE_PER_MINUTE="3") as c:
        await c.command().run("migrate")
        seller, alice, bob = [await signup(c, n) for n in ("Sally Seller", "Alice", "Bob")]
        aid = (await new_auction(c, seller))["id"]
        amount = 1000
        for _ in range(3):
            (
                await c.post_json(
                    f"/api/auctions/{aid}/bids", {"amount": amount}, headers=alice.headers
                )
            ).assert_created()
            amount += 100
        limited = await c.post_json(
            f"/api/auctions/{aid}/bids", {"amount": amount}, headers=alice.headers
        )
        limited.assert_status(429)
        assert int(limited.headers["retry-after"]) >= 1
        # the limit is per bidder, not global
        (
            await c.post_json(f"/api/auctions/{aid}/bids", {"amount": amount}, headers=bob.headers)
        ).assert_created()
        # window resets with the (controllable) clock
        c.travel(timedelta(seconds=61))
        (
            await c.post_json(
                f"/api/auctions/{aid}/bids", {"amount": amount + 100}, headers=alice.headers
            )
        ).assert_created()


@pytest.mark.parametrize("mode", ["both", "redis"])
async def test_concurrent_bidders_in_one_process_stay_consistent(mode: str, tmp_path: Path) -> None:
    """Asyncio contention on one app (memory cache lock + file SQLite): no lost update.

    A file DB is required: with ``sqlite+aiosqlite:///:memory:`` the single shared connection
    raises "cannot start a transaction within a transaction" (see FINDINGS.md).
    """
    async with build_client(
        AUCTION_LOCK_MODE=mode,
        AUCTION_BID_RATE_PER_MINUTE="0",
        DB_URL=f"sqlite+aiosqlite:///{tmp_path / 'c.db'}",
    ) as c:
        await c.command().run("migrate")
        seller = await signup(c, "Sally Seller")
        bidders = [await signup(c, f"Bidder {i}") for i in range(12)]
        aid = (await new_auction(c, seller, start=1000))["id"]

        async def bid(i: int) -> int:
            res = await c.post_json(
                f"/api/auctions/{aid}/bids", {"amount": 1000 + i * 100}, headers=bidders[i].headers
            )
            return res.status_code

        statuses = await asyncio.gather(*(bid(i) for i in range(12)))
        assert set(statuses) <= {201, 422}
        db = c.app.db
        bids = await db.table("bids").where("auction_id", aid).order_by("id").get()
        amounts = [b["amount"] for b in bids]
        auction = await db.table("auctions").where("id", aid).first()
        assert auction is not None
        assert amounts == sorted(amounts) and len(set(amounts)) == len(amounts)
        assert auction["current_price"] == max(amounts) == auction["current_price"]
        assert auction["bid_count"] == len(bids) == statuses.count(201)
        assert auction["highest_bidder_id"] == bids[-1]["bidder_id"]


async def test_invalid_lock_mode_fails_fast_at_startup() -> None:
    with pytest.raises(StartupError, match="AUCTION_LOCK_MODE"):
        async with build_client(AUCTION_LOCK_MODE="yolo"):
            pass
