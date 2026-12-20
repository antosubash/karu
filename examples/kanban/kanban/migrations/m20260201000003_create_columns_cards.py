"""Create board columns and cards (soft-deletable, versioned for optimistic locking)."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


async def up(schema: Schema) -> None:
    def columns(t: Blueprint) -> None:
        t.id()
        t.foreign_id("board_id")
        t.string("name", 80)
        t.integer("position").default(0)
        t.timestamps_tz()
        t.foreign("board_id", "boards", on_delete="cascade")

    def cards(t: Blueprint) -> None:
        t.id()
        t.foreign_id("board_id")
        t.foreign_id("column_id")
        t.foreign_id("assignee_id").nullable()
        t.string("title", 200)
        t.text("description").nullable()
        t.integer("position").default(0)
        t.integer("version").default(1)
        t.timestamps_tz()
        t.soft_deletes_tz()
        t.index(["board_id", "column_id", "position"])
        t.foreign("board_id", "boards", on_delete="cascade")
        t.foreign("column_id", "columns", on_delete="cascade")

    await schema.create("columns", columns)
    await schema.create("cards", cards)


MIGRATION = Migration(name="m20260201000003_create_columns_cards", up=up)
