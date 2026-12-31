"""The package's migrations, oldest first. Add new ones at the end."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


def _define_entries(t: Blueprint) -> None:
    t.string("id", length=36).primary()
    t.string("batch_id", length=36).index()
    t.string("family_hash", length=64).nullable().index()
    t.string("type", length=32).index()
    t.string("status", length=32).nullable().index()
    t.float_("duration_ms").nullable().index()
    t.string("user_id", length=255).nullable().index()
    t.string("summary", length=500)
    t.json("content")
    t.timestamp_tz("occurred_at").index()
    t.index(["type", "occurred_at"])
    t.index(["type", "family_hash", "occurred_at"])


async def _create_entries(schema: Schema) -> None:
    await schema.create("monitor_entries", _define_entries)


def _define_entry_tags(t: Blueprint) -> None:
    t.string("entry_id", length=36).index()
    t.string("tag", length=255).index()
    t.primary("entry_id", "tag")
    t.index(["tag", "entry_id"])


async def _create_entry_tags(schema: Schema) -> None:
    await schema.create("monitor_entry_tags", _define_entry_tags)


def _define_aggregates(t: Blueprint) -> None:
    t.big_integer("bucket")
    t.integer("period")
    t.string("type", length=32)
    t.string("key_hash", length=64)
    t.string("key", length=500)
    t.big_integer("count")
    t.float_("sum_value")
    t.float_("max_value")
    t.primary("bucket", "period", "type", "key_hash")
    t.index(["period", "type", "bucket"])


async def _create_aggregates(schema: Schema) -> None:
    await schema.create("monitor_aggregates", _define_aggregates)


MIGRATIONS: tuple[Migration, ...] = (
    Migration(name="monitor_0001_create_monitor_entries", up=_create_entries),
    Migration(name="monitor_0002_create_monitor_entry_tags", up=_create_entry_tags),
    Migration(name="monitor_0003_create_monitor_aggregates", up=_create_aggregates),
)
