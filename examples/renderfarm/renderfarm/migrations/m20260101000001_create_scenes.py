"""scenes table."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await schema.create(
        "scenes",
        lambda t: (
            t.id(),
            t.string("name", 160),
            t.string("path", 255),
            t.integer("size"),
            t.integer("frames"),
            t.string("preview_path", 255).nullable(),
            t.timestamps_tz(),
            t.soft_deletes_tz(),
        ),
    )


MIGRATION = Migration(name="m20260101000001_create_scenes", up=up)
