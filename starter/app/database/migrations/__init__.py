"""Migration definitions for the Karu starter application."""

from __future__ import annotations

from app.database.migrations.m20260101000000_create_notes import MIGRATION as CREATE_NOTES
from app.database.migrations.m20260101000001_create_users import MIGRATION as CREATE_USERS
from app.database.migrations.m20260101000002_create_sessions import MIGRATION as CREATE_SESSIONS
from karu.ai import conversations_migration

MIGRATIONS = (
    CREATE_NOTES,
    CREATE_USERS,
    CREATE_SESSIONS,
    conversations_migration(name="m20260101000003_create_ai_conversations"),
)

__all__ = ["MIGRATIONS"]
