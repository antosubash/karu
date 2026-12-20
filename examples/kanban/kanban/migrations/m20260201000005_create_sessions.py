"""Create the sessions table (only used when SESSION_DRIVER=database)."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Schema
from karu.session import create_sessions_table


async def up(schema: Schema) -> None:
    await create_sessions_table(schema)


MIGRATION = Migration(name="m20260201000005_create_sessions", up=up)
