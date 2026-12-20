"""Create api_keys, events and event_samples tables."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await schema.create(
        "api_keys",
        lambda t: (
            t.id(),
            t.string("name", 120),
            t.string("key_hash", 64).unique(),
            t.string("key_prefix", 16),
            t.integer("rate_limit").default(600),
            t.boolean("active").default(True),
            t.timestamps_tz(),
        ),
    )
    await schema.create(
        "events",
        lambda t: (
            t.id(),
            t.foreign_id("api_key_id").index(),
            t.string("event_uid", 80).unique(),
            t.string("metric", 120),
            t.float_("value"),
            t.json("tags").nullable(),
            t.timestamp_tz("ts"),
            t.timestamp_tz("bucket"),
            t.timestamp_tz("created_at").nullable(),
            t.index(["metric", "bucket"], name="events_metric_bucket_idx"),
        ),
    )
    await schema.create(
        "event_samples",
        lambda t: (
            t.id(),
            t.foreign_id("api_key_id"),
            t.string("metric", 120),
            t.json("payload"),
            t.timestamp_tz("created_at").nullable(),
        ),
    )


MIGRATION = Migration(name="m20260101000000_create_ingest", up=up)
