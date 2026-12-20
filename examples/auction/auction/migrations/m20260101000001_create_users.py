"""Create users."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await schema.create(
        "users",
        lambda t: (
            t.id(),
            t.string("name", 120),
            t.string("email", 255).unique(),
            t.string("password", 255),
            t.boolean("is_admin").default(False),
            t.string("remember_token_hash", 64).nullable(),
            t.timestamp_tz("email_verified_at").nullable(),
            t.timestamps_tz(),
        ),
    )


MIGRATION = Migration(name="m20260101000001_create_users", up=up)
