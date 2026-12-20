"""Create auctions, bids and the watcher pivot."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


async def up(schema: Schema) -> None:
    def auctions(t: Blueprint) -> None:
        t.id()
        t.foreign_id("seller_id")
        t.string("title", 200)
        t.text("description").nullable()
        t.big_integer("starting_price")
        t.big_integer("min_increment").default(100)
        t.big_integer("current_price").default(0)
        t.foreign_id("highest_bidder_id").nullable()
        t.integer("bid_count").default(0)
        t.string("status", 16).default("open")
        t.timestamp_tz("ends_at")
        t.timestamp_tz("closed_at").nullable()
        t.foreign_id("winner_id").nullable()
        t.string("closed_by", 120).nullable()
        t.timestamps_tz()
        t.foreign("seller_id", "users", on_delete="cascade")
        t.index(["status", "ends_at"])

    def bids(t: Blueprint) -> None:
        t.id()
        t.foreign_id("auction_id")
        t.foreign_id("bidder_id")
        t.big_integer("amount")
        t.timestamp_tz("created_at")
        t.foreign("auction_id", "auctions", on_delete="cascade")
        t.foreign("bidder_id", "users", on_delete="cascade")
        # DB-level safety net: two accepted bids can never share an amount.
        t.unique(["auction_id", "amount"])

    def watchers(t: Blueprint) -> None:
        t.foreign_id("auction_id")
        t.foreign_id("user_id")
        t.foreign("auction_id", "auctions", on_delete="cascade")
        t.foreign("user_id", "users", on_delete="cascade")
        t.unique(["auction_id", "user_id"])

    await schema.create("auctions", auctions)
    await schema.create("bids", bids)
    await schema.create("auction_watchers", watchers)


MIGRATION = Migration(name="m20260101000002_create_auctions", up=up)
