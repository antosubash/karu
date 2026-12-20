"""renders, frames and render_events tables."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await schema.create(
        "renders",
        lambda t: (
            t.id(),
            t.foreign_id("scene_id"),
            t.string("status", 24),
            t.integer("total_frames"),
            t.string("connection", 24),
            t.string("batch_id", 64).nullable(),
            t.string("output_path", 255).nullable(),
            t.string("checksum", 64).nullable(),
            t.timestamp_tz("finished_at").nullable(),
            t.timestamps_tz(),
            t.index(["status"]),
        ),
    )
    await schema.create(
        "frames",
        lambda t: (
            t.id(),
            t.foreign_id("render_id"),
            t.integer("number"),
            t.string("status", 24),
            t.integer("runs"),
            t.boolean("poison"),
            t.boolean("flaky"),
            t.integer("worker_pid").nullable(),
            t.string("path", 255).nullable(),
            t.string("checksum", 64).nullable(),
            t.text("error").nullable(),
            t.timestamp_tz("started_at").nullable(),
            t.timestamp_tz("finished_at").nullable(),
            t.unique(["render_id", "number"]),
        ),
    )
    await schema.create(
        "render_events",
        lambda t: (
            t.id(),
            t.integer("render_id").nullable(),
            t.string("kind", 48),
            t.integer("source_pid"),
            t.text("detail").nullable(),
            t.timestamp_tz("created_at"),
            t.index(["render_id"]),
        ),
    )


MIGRATION = Migration(name="m20260101000002_create_renders", up=up)
