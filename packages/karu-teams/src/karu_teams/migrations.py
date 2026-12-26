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


def _define_teams(t: Blueprint) -> None:
    t.ulid().primary()
    t.string("name", 100)
    t.string("slug", 64).unique()
    t.timestamp_tz("created_at")


def _define_members(t: Blueprint) -> None:
    t.id()
    t.ulid("team_id").constrained("teams", on_delete="cascade")
    t.string("user_id")
    t.string("account_created_at").nullable()
    t.string("role", 64)
    t.timestamp_tz("joined_at")
    t.unique("team_id", "user_id")
    t.index("user_id")


async def _create_teams(schema: Schema) -> None:
    await schema.create("teams", _define_teams)
    await schema.create("teams_members", _define_members)


def _define_invitations(t: Blueprint) -> None:
    t.ulid().primary()
    t.ulid("team_id").constrained("teams", on_delete="cascade")
    t.string("email")
    t.string("role", 64)
    t.string("token_hash", 64).unique()  # also the index that finds an invitation by its link
    t.string("invited_by")
    t.string("inviter_created_at").nullable()
    t.timestamp_tz("expires_at").index()
    t.timestamp_tz("created_at")
    t.unique("team_id", "email")


async def _create_invitations(schema: Schema) -> None:
    await schema.create("teams_invitations", _define_invitations)


MIGRATIONS: tuple[Migration, ...] = (
    Migration(name="teams_0001_create_roles", up=_create_roles),
    Migration(name="teams_0002_create_teams", up=_create_teams),
    Migration(name="teams_0003_create_invitations", up=_create_invitations),
)
