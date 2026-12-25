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


def _define_changes(t: Blueprint) -> None:
    t.id()
    t.timestamp_tz("made_at").index()
    t.string("action")
    t.text("target")
    t.string("section").nullable()
    t.text("fields").nullable()
    t.string("user_id").nullable()
    t.string("user_name").nullable()
    t.index(["section", "target"])


async def _create_changes(schema: Schema) -> None:
    await schema.create("admin_changes", _define_changes)


def _define_setup(t: Blueprint) -> None:
    t.string("slot", length=32).primary()
    t.string("user_id")
    t.string("email")
    t.timestamp_tz("completed_at")


async def _create_setup(schema: Schema) -> None:
    await schema.create("admin_setup", _define_setup)


MIGRATIONS: tuple[Migration, ...] = (
    Migration(name="admin_0001_create_members", up=_create_members),
    Migration(name="admin_0002_create_task_runs", up=_create_task_runs),
    Migration(name="admin_0003_create_changes", up=_create_changes),
    Migration(name="admin_0004_create_setup", up=_create_setup),
)
