"""Auction CRUD, Sometimes[T] PATCH, policies, pagination, watchlist, Precognition."""

from __future__ import annotations

from auction_testkit import new_auction, signup
from karu.testing import TestClient


async def test_create_validates_and_formats_money(client: TestClient) -> None:
    seller = await signup(client, "Sally Seller")
    (await client.post_json("/api/auctions", {"title": "x"})).assert_unauthorized()
    bad = await client.post_json(
        "/api/auctions", {"title": "ab", "starting_price": -5}, headers=seller.headers
    )
    bad.assert_validation_errors(["title", "starting_price"])
    auction = await new_auction(client, seller, start=123456)
    assert auction["current_price_display"] == "$1,234.56"
    assert auction["status"] == "open"


async def test_create_precognition(client: TestClient) -> None:
    seller = await signup(client, "Sally Seller")
    res = await client.with_precognition("title").post(
        "/api/auctions", json={"title": "ab", "starting_price": 0}, headers=seller.headers
    )
    res.assert_validation_errors(["title"])
    assert "starting_price" not in res.json()["errors"]
    ok = await client.with_precognition().post(
        "/api/auctions", json={"title": "Fine title", "starting_price": 500}, headers=seller.headers
    )
    ok.assert_successful_precognition()
    assert await client.app.db.table("auctions").count() == 0


async def test_patch_distinguishes_omitted_from_null(client: TestClient) -> None:
    seller = await signup(client, "Sally Seller")
    aid = (await new_auction(client, seller, description="old text"))["id"]
    res = await client.patch(
        f"/api/auctions/{aid}", json={"title": "New Title"}, headers=seller.headers
    )
    res.assert_ok()
    assert res.json()["title"] == "New Title" and res.json()["description"] == "old text"
    res = await client.patch(
        f"/api/auctions/{aid}", json={"description": None}, headers=seller.headers
    )
    assert res.json()["description"] is None and res.json()["title"] == "New Title"
    empty = await client.patch(f"/api/auctions/{aid}", json={}, headers=seller.headers)
    empty.assert_ok()


async def test_edit_and_cancel_policies(client: TestClient) -> None:
    seller, other, bidder = [await signup(client, n) for n in ("Sally Seller", "Mallory", "Bea")]
    aid = (await new_auction(client, seller))["id"]
    (
        await client.patch(f"/api/auctions/{aid}", json={"title": "Hax"}, headers=other.headers)
    ).assert_forbidden()
    (await client.delete(f"/api/auctions/{aid}", headers=other.headers)).assert_forbidden()
    (
        await client.post_json(
            f"/api/auctions/{aid}/bids", {"amount": 2000}, headers=bidder.headers
        )
    ).assert_created()
    locked = await client.patch(
        f"/api/auctions/{aid}", json={"title": "Late"}, headers=seller.headers
    )
    locked.assert_forbidden()  # auctions with bids are frozen
    aid2 = (await new_auction(client, seller))["id"]
    (await client.delete(f"/api/auctions/{aid2}", headers=seller.headers)).assert_no_content()
    (
        await client.get(f"/api/auctions/{aid2}")
    ).assert_not_found()  # cancelled => hidden (deny_as_not_found)


async def test_listing_filters_sort_and_pagination(client: TestClient) -> None:
    seller = await signup(client, "Sally Seller")
    for i in range(5):
        await new_auction(
            client, seller, start=1000 + i * 100, title=f"Lamp {i}" if i < 3 else f"Chair {i}"
        )
    page = (await client.get("/api/auctions?per_page=2&page=2")).json()
    assert page["total"] == 5 and page["last_page"] == 3 and len(page["items"]) == 2
    lamps = (await client.get("/api/auctions?q=Lamp")).json()
    assert lamps["total"] == 3
    priciest = (await client.get("/api/auctions?sort=price&per_page=1")).json()
    assert priciest["items"][0]["starting_price"] == 1400
    assert (await client.get("/api/auctions?status=closed")).json()["total"] == 0


async def test_watchlist_exists_rule_and_relations(client: TestClient) -> None:
    seller, fan = await signup(client, "Sally Seller"), await signup(client, "Fan")
    aid = (await new_auction(client, seller))["id"]
    (
        await client.post_json("/api/watchlist", {"auction_id": 9999}, headers=fan.headers)
    ).assert_validation_errors(["auction_id"])
    (
        await client.post_json("/api/watchlist", {"auction_id": aid}, headers=fan.headers)
    ).assert_created()
    (
        await client.post_json("/api/watchlist", {"auction_id": aid}, headers=fan.headers)
    ).assert_created()  # idempotent
    items = (await client.get("/api/watchlist", headers=fan.headers)).json()["items"]
    assert [a["id"] for a in items] == [aid]
    assert await client.app.db.table("auction_watchers").count() == 1
    (await client.delete(f"/api/watchlist/{aid}", headers=fan.headers)).assert_no_content()
    assert (await client.get("/api/watchlist", headers=fan.headers)).json()["items"] == []


async def test_manual_close_requires_seller_or_admin_and_show_has_seller(
    client: TestClient,
) -> None:
    seller, other = await signup(client, "Sally Seller"), await signup(client, "Mallory")
    aid = (await new_auction(client, seller))["id"]
    (await client.post(f"/api/auctions/{aid}/close", headers=other.headers)).assert_forbidden()
    closed = await client.post(f"/api/auctions/{aid}/close", headers=seller.headers)
    closed.assert_ok()
    assert closed.json()["status"] == "closed" and closed.json()["closed_by"]
    again = await client.post(f"/api/auctions/{aid}/close", headers=seller.headers)
    again.assert_status(409)
    shown = (await client.get(f"/api/auctions/{aid}")).json()
    assert shown["seller"]["name"] == "Sally Seller"
    (await client.get("/api/auctions/abc")).assert_not_found()  # route constraint \d+
