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


MIGRATIONS: tuple[Migration, ...] = (
    Migration(name="admin_0001_create_members", up=_create_members),
)
