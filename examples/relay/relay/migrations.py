"""Forward-only migrations for Relay (registered by ``RelayPackage``)."""

from __future__ import annotations

from karu.migrate import Migration
from karu.queue import create_queue_tables
from karu.schema import Blueprint, Schema

__all__ = ["MIGRATIONS"]


async def _users(s: Schema) -> None:
    def define(t: Blueprint) -> None:
        t.id()
        t.string("name", 120)
        t.string("email", 255).unique()
        t.string("api_token_hash", 64).unique()
        t.timestamp_tz("last_seen_at").nullable()
        t.timestamp_tz("digest_sent_at").nullable()
        t.timestamps_tz()

    await s.create("users", define)


async def _rooms(s: Schema) -> None:
    def rooms(t: Blueprint) -> None:
        t.id()
        t.string("slug", 64).unique()
        t.string("name", 120)
        t.boolean("is_private").default(False)
        t.foreign_id("owner_id").nullable()
        t.foreign("owner_id", "users", on_delete="set null")
        t.timestamps_tz()

    def pivot(t: Blueprint) -> None:
        t.foreign_id("room_id")
        t.foreign_id("user_id")
        t.foreign("room_id", "rooms", on_delete="cascade")
        t.foreign("user_id", "users", on_delete="cascade")
        t.primary("room_id", "user_id")

    await s.create("rooms", rooms)
    await s.create("room_user", pivot)


async def _messages(s: Schema) -> None:
    def define(t: Blueprint) -> None:
        t.id()
        t.foreign_id("room_id")
        t.foreign_id("user_id").nullable()
        t.foreign_id("integration_id").nullable()
        t.big_integer("seq").nullable()
        t.text("body")
        t.timestamp_tz("created_at").nullable()
        t.foreign("room_id", "rooms", on_delete="cascade")
        t.index(["room_id", "id"])

    await s.create("messages", define)


async def _hooks(s: Schema) -> None:
    def webhooks(t: Blueprint) -> None:
        t.id()
        t.foreign_id("room_id")
        t.string("url", 500)
        t.text("secret")
        t.boolean("active").default(True)
        t.timestamps_tz()
        t.foreign("room_id", "rooms", on_delete="cascade")

    def integrations(t: Blueprint) -> None:
        t.id()
        t.foreign_id("room_id")
        t.string("name", 120)
        t.text("secret")
        t.timestamps_tz()
        t.foreign("room_id", "rooms", on_delete="cascade")

    await s.create("webhooks", webhooks)
    await s.create("integrations", integrations)
    await create_queue_tables(s)


MIGRATIONS = (
    Migration(name="m20261201000000_create_users", up=_users),
    Migration(name="m20261201000001_create_rooms", up=_rooms),
    Migration(name="m20261201000002_create_messages", up=_messages),
    Migration(name="m20261201000003_create_hooks", up=_hooks),
)
