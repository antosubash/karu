"""Create the database-queue tables (used when QUEUE_DRIVER=database)."""

from __future__ import annotations

from karu.migrate import Migration
from karu.queue import create_queue_tables
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await create_queue_tables(schema)


MIGRATION = Migration(name="m20260101000003_create_queue_tables", up=up)
