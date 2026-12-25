"""The package's migrations, oldest first. Add new ones at the end."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


def _define_roles(t: Blueprint) -> None:
    t.id()
    t.string("user_id")
    t.string("role", 64)
    t.string("email").nullable()
    t.string("account_created_at").nullable()
    t.timestamp_tz("granted_at")
    t.unique("user_id", "role")  # also the index that finds the roles of a user


async def _create_roles(schema: Schema) -> None:
    await schema.create("teams_roles", _define_roles)


MIGRATIONS: tuple[Migration, ...] = (Migration(name="teams_0001_create_roles", up=_create_roles),)
