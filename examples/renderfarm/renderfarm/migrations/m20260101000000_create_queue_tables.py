"""jobs / failed_jobs / job_batches tables for the database queue driver and batch store."""

from __future__ import annotations

from karu.migrate import Migration
from karu.queue import create_queue_tables
from karu.schema import Schema


async def up(schema: Schema) -> None:
    await create_queue_tables(schema)


MIGRATION = Migration(name="m20260101000000_create_queue_tables", up=up)
