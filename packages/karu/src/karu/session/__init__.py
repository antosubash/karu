"""Karu session package: JSON-only stores, web security middleware, and CSRF protection."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from karu.session.middleware import EncryptCookies, StartSession, ValidateCSRFToken
from karu.session.session import (
    SESSION_SCOPE_KEY,
    CSRFTokenMismatchError,
    Session,
    SessionTooLargeError,
    current_session,
    generate_session_id,
    is_valid_session_id,
)
from karu.session.stores import (
    MAX_COOKIE_HEADER_BYTES,
    CookieSessionStore,
    FileSessionStore,
    MemorySessionStore,
    SessionStore,
)

if TYPE_CHECKING:
    from karu.redis.stores import RedisSessionStore
    from karu.session.database import DatabaseSessionStore, create_sessions_table


# Hidden from type checkers, which would read any name as ``Any``.
if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        if name == "RedisSessionStore":
            from karu.redis.stores import RedisSessionStore

            return RedisSessionStore
        if name in ("DatabaseSessionStore", "create_sessions_table"):
            from karu.session import database as _database

            return getattr(_database, name)
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "MAX_COOKIE_HEADER_BYTES",
    "SESSION_SCOPE_KEY",
    "CSRFTokenMismatchError",
    "CookieSessionStore",
    "DatabaseSessionStore",
    "EncryptCookies",
    "FileSessionStore",
    "MemorySessionStore",
    "RedisSessionStore",
    "Session",
    "SessionStore",
    "SessionTooLargeError",
    "StartSession",
    "ValidateCSRFToken",
    "create_sessions_table",
    "current_session",
    "generate_session_id",
    "is_valid_session_id",
]
