"""Models, relations, factories, seeders, migrations, helpers, RefreshDatabase, wiring."""

from __future__ import annotations

from datetime import timedelta

from auction.factories import AuctionFactory, BidFactory, UserFactory
from auction.models import Auction, Bid, User
from auction_testkit import build_client
from karu import date, model, number
from karu import str as kstr
from karu.db import QueryEvent
from karu.testing import TestClient


async def test_migrate_status_and_fresh(client: TestClient) -> None:
    status = await client.command().run("migrate:status")
    assert status.exit_code == 0 and "m20260101000002_create_auctions" in status.output
    fresh = await client.command().run("migrate:fresh", "--force")
    assert fresh.exit_code == 0


async def test_factories_and_relations_eager_load_without_n_plus_one(client: TestClient) -> None:
    db = client.app.db
    async with client.scope():
        users = await UserFactory().count(3).create(db=db)
        auctions = await AuctionFactory().count(4).create(db=db, seller_id=users[0].id)
        for a in auctions:
            await (
                BidFactory()
                .count(2)
                .sequence({"amount": 1000}, {"amount": 2000})
                .create(db=db, auction_id=a.id, bidder_id=users[1].id)
            )
        events: list[QueryEvent] = []
        db.on_query(events.append)
        loaded = await model.query(Auction).with_("seller", "bids", "top_bid").order_by("id").get()
        assert len(loaded) == 4
        assert len(events) == 4  # auctions + seller + bids + top_bid: constant, not per-row
        assert all(len(a.bids) == 2 and a.top_bid and a.top_bid.amount == 2000 for a in loaded)
        assert loaded[0].seller is not None and loaded[0].seller.id == users[0].id
        found = await model.query(Bid).where_between("amount", 1500, 2500).count()
        assert found == 4


async def test_factory_state_and_make_do_not_touch_the_database() -> None:
    made = AuctionFactory().expired().make(seller_id=1)
    assert made.id is None and made.ends_at < date.now()
    assert UserFactory().make().email


async def test_seeder_via_db_seed_command(client: TestClient) -> None:
    res = await client.command().run("db:seed", "--force")
    assert res.exit_code == 0, res.output
    async with client.scope():
        assert await model.query(User).count() == 9  # admin + 3 sellers + 5 bidders
        assert await model.query(Auction).count() == 9
        admin = await model.query(User).where("email", "admin@auction.test").first()
    assert admin is not None and admin.is_admin
    # seeded users can log in with the documented password
    login = await client.post_json(
        "/api/auth/login", {"email": "admin@auction.test", "password": "secret-password-1"}
    )
    login.assert_ok()


async def test_refresh_database_rolls_back_between_tests() -> None:
    async with build_client() as c:
        async with c.refresh_database(), c.scope():
            await model.create(User, {"name": "T", "email": "t@x.io", "password": "x"})
            assert await model.query(User).count() == 1
        async with c.refresh_database(), c.scope():
            assert await model.query(User).count() == 0


def test_number_str_and_date_helpers() -> None:
    assert number.cents(1999) == "$19.99"
    assert number.cents(123456789) == "$1,234,567.89"
    assert number.ordinal(3) == "3rd" and number.abbreviate(1_500_000, precision=1) == "1.5M"
    assert kstr.slug("Vintage Clock #7!") == "vintage-clock-7"
    assert kstr.limit("a" * 200, 10) == "aaaaaaaaaa..."
    assert kstr.mask("alice@example.com", "*", 3, 5) == "ali*****ample.com"
    base = date.now()
    assert date.add_days(base, 1) - base == timedelta(days=1)
    assert date.is_future(date.now() + timedelta(seconds=5))


async def test_routes_are_named_and_urls_generate(client: TestClient) -> None:
    assert client.get_route("auctions.show", 7).endswith("/api/auctions/7")
    assert client.get_route("home") == "http://localhost/"
    listing = await client.command().run("route:list")
    for name in ("bids.place", "auctions.feed", "watchlist.add", "ws"):
        assert name in listing.output
    (await client.get("/up")).assert_ok()
    (await client.get("/")).assert_see("Auction House")
