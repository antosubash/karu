"""Create the notes table for the Karu starter application."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await schema.create(
        "notes",
        lambda t: (
            t.id(),
            t.string("title", 200),
            t.text("body").nullable(),
            t.timestamps_tz(),
        ),
    )


MIGRATION = Migration(name="m20260101000000_create_notes", up=up)
