"""The package's migrations, oldest first. Add new ones at the end."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


def _define_members(t: Blueprint) -> None:
    t.id()
    t.string("user_id").unique()
    t.string("email")
    t.string("account_created_at").nullable()
    t.timestamps_tz()


async def _create_members(schema: Schema) -> None:
    await schema.create("admin_members", _define_members)


def _define_task_runs(t: Blueprint) -> None:
    t.id()
    t.string("task").unique()
    t.string("status")
    t.timestamp_tz("started_at")
    t.timestamp_tz("seen_at").nullable()
    t.timestamp_tz("succeeded_at").nullable()
    t.float_("duration_ms").nullable()
    t.text("error").nullable()


async def _create_task_runs(schema: Schema) -> None:
    await schema.create("admin_task_runs", _define_task_runs)


MIGRATIONS: tuple[Migration, ...] = (
    Migration(name="admin_0001_create_members", up=_create_members),
    Migration(name="admin_0002_create_task_runs", up=_create_task_runs),
)
