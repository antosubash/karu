"""Database migrations for {{app_name}}, applied in order by `python main.py migrate`.

`python main.py make:migration <name>` adds new migrations to this tuple.
"""

from __future__ import annotations

from karu.migrate import Migration

from app.database.migrations.m20260101000000_create_users import MIGRATION as CREATE_USERS

MIGRATIONS: tuple[Migration, ...] = (CREATE_USERS,)

__all__ = ["MIGRATIONS"]
