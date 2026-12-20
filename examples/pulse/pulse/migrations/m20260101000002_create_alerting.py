"""Create alert rules, webhook endpoints, fired alerts and webhook deliveries."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await schema.create(
        "alert_rules",
        lambda t: (
            t.id(),
            t.string("name", 120),
            t.string("metric", 120),
            t.string("agg", 8),
            t.string("op", 4),
            t.float_("threshold"),
            t.boolean("active").default(True),
            t.timestamps_tz(),
        ),
    )
    await schema.create(
        "webhook_endpoints",
        lambda t: (
            t.id(),
            t.string("name", 120),
            t.string("url", 500),
            t.text("secret"),
            t.boolean("active").default(True),
            t.timestamps_tz(),
        ),
    )
    await schema.create(
        "alerts",
        lambda t: (
            t.id(),
            t.foreign_id("rule_id").index(),
            t.float_("value"),
            t.timestamp_tz("bucket"),
            t.timestamp_tz("fired_at"),
        ),
    )
    await schema.create(
        "deliveries",
        lambda t: (
            t.id(),
            t.foreign_id("alert_id").index(),
            t.foreign_id("endpoint_id").index(),
            t.string("status", 16).default("pending"),
            t.integer("attempts").default(0),
            t.integer("last_status").nullable(),
            t.string("last_error", 300).nullable(),
            t.timestamp_tz("delivered_at").nullable(),
            t.timestamps_tz(),
        ),
    )


MIGRATION = Migration(name="m20260101000002_create_alerting", up=up)
