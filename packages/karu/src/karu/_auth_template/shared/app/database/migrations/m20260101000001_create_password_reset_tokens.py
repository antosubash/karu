"""Create the table that holds password reset tokens."""

from __future__ import annotations

from karu.auth import create_password_reset_tokens_table
from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    """Create the password_reset_tokens table."""
    await create_password_reset_tokens_table(schema)


MIGRATION = Migration(name="m20260101000001_create_password_reset_tokens", up=up)
