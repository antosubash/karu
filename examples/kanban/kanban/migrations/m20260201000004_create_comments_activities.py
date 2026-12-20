"""Create polymorphic comments and the board activity log."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


async def up(schema: Schema) -> None:
    def comments(t: Blueprint) -> None:
        t.id()
        t.foreign_id("user_id")
        t.text("body")
        t.string("commentable_type", 40)
        t.foreign_id("commentable_id")
        t.timestamps_tz()
        t.index(["commentable_type", "commentable_id"])
        t.foreign("user_id", "users", on_delete="cascade")

    def activities(t: Blueprint) -> None:
        t.id()
        t.foreign_id("board_id")
        t.foreign_id("user_id").nullable()
        t.string("action", 60)
        t.string("subject_type", 40)
        t.foreign_id("subject_id")
        t.json("meta").nullable()
        t.timestamps_tz()
        t.index(["board_id", "created_at"])
        t.foreign("board_id", "boards", on_delete="cascade")

    await schema.create("comments", comments)
    await schema.create("activities", activities)


MIGRATION = Migration(name="m20260201000004_create_comments_activities", up=up)
