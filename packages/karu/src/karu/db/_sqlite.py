"""SQLite engine helpers: in-memory detection, connect/begin events, shared-connection pool."""

from __future__ import annotations

from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

__all__ = ["MEMORY_POOL_TIMEOUT", "configure_sqlite_events", "is_sqlite_memory"]

MEMORY_POOL_TIMEOUT = 30.0


def is_sqlite_memory(url: str) -> bool:
    """Return True if a SQLite URL targets an in-memory database."""
    lowered = url.lower()
    return ":memory:" in lowered or "mode=memory" in lowered


def _lower(value: Any) -> str | None:
    return None if value is None else str(value).lower()


def configure_sqlite_events(engine: AsyncEngine, *, memory: bool) -> None:
    @event.listens_for(engine.sync_engine, "connect")
    def _on_connect(dbapi_conn: Any, _connection_record: Any) -> None:
        # Disable Python sqlite3 implicit transactions so SQLAlchemy controls BEGIN/COMMIT.
        dbapi_conn.isolation_level = None
        # SQLite's own lower() only changes A to Z.
        dbapi_conn.create_function("karu_lower", 1, _lower, deterministic=True)
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON")
            if not memory:
                cursor.execute("PRAGMA journal_mode = WAL")
                cursor.execute("PRAGMA synchronous = NORMAL")
                cursor.execute("PRAGMA busy_timeout = 5000")
        finally:
            cursor.close()

    @event.listens_for(engine.sync_engine, "begin")
    def _on_begin(conn: Any) -> None:
        if conn.get_execution_options().get("isolation_level") == "AUTOCOMMIT":
            return
        # Explicit BEGIN enables transactional DDL in SQLite.
        conn.exec_driver_sql("BEGIN")
