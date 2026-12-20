"""Create boards and the board_user membership pivot."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


async def up(schema: Schema) -> None:
    def boards(t: Blueprint) -> None:
        t.id()
        t.foreign_id("owner_id")
        t.string("name", 120)
        t.string("slug", 140).unique()
        t.text("description").nullable()
        t.timestamps_tz()
        t.foreign("owner_id", "users", on_delete="cascade")

    def pivot(t: Blueprint) -> None:
        t.id()
        t.foreign_id("board_id")
        t.foreign_id("user_id")
        t.string("role", 20).default("member")
        t.timestamps_tz()
        t.unique(["board_id", "user_id"])
        t.foreign("board_id", "boards", on_delete="cascade")
        t.foreign("user_id", "users", on_delete="cascade")

    await schema.create("boards", boards)
    await schema.create("board_user", pivot)


MIGRATION = Migration(name="m20260201000002_create_boards", up=up)
