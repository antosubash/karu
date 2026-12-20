"""Create the minute-bucket rollups table."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await schema.create(
        "rollups",
        lambda t: (
            t.id(),
            t.string("metric", 120),
            t.timestamp_tz("bucket"),
            t.big_integer("count"),
            t.float_("sum"),
            t.float_("min"),
            t.float_("max"),
            t.timestamp_tz("updated_at").nullable(),
            t.unique(["metric", "bucket"], name="rollups_metric_bucket_uq"),
        ),
    )


MIGRATION = Migration(name="m20260101000001_create_rollups", up=up)
