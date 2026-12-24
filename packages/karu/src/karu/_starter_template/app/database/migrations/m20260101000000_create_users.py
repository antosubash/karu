"""Create the users table for {{app_name}}."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


def _users(t: Blueprint) -> None:
    t.id()
    t.string("name", 120)
    t.string("email", 255).unique()
    t.string("password", 255)
    t.string("remember_token_hash", 64).nullable()
    t.timestamp_tz("email_verified_at").nullable()
    t.timestamps_tz()


async def up(schema: Schema) -> None:
    await schema.create("users", _users)


MIGRATION = Migration(name="m20260101000000_create_users", up=up)
