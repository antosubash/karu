"""SQLite engine helpers: in-memory detection, connect/begin events, shared-connection pool."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from karu.db.types import to_sqlite_value

__all__ = [
    "MEMORY_POOL_TIMEOUT",
    "begin_as_reader",
    "begin_as_writer",
    "configure_sqlite_events",
    "is_sqlite_memory",
]

MEMORY_POOL_TIMEOUT = 30.0

_BEGIN_OPTION = "karu_sqlite_begin"
_QUERY_ONLY = "karu_query_only"


async def begin_as_writer(conn: AsyncConnection) -> AsyncConnection:
    """Make the next transaction on ``conn`` take SQLite's write lock when it begins.

    SQLite refuses, without waiting, to turn an outdated read into a write. Other databases ignore
    the option.
    """
    return await conn.execution_options(**{_BEGIN_OPTION: "BEGIN IMMEDIATE"})


async def begin_as_reader(conn: AsyncConnection) -> AsyncConnection:
    """Make the database refuse changes on ``conn`` until it goes back to the pool."""
    if conn.dialect.name == "postgresql":
        return await conn.execution_options(postgresql_readonly=True)
    record: Any = (await conn.get_raw_connection())._connection_record
    record.info[_QUERY_ONLY] = True
    await conn.exec_driver_sql("PRAGMA query_only = ON")
    return conn


def is_sqlite_memory(url: str) -> bool:
    """Return True if a SQLite URL targets an in-memory database."""
    lowered = url.lower()
    return ":memory:" in lowered or "mode=memory" in lowered


def _to_sqlite_params(params: Any) -> Any:
    if isinstance(params, list):  # one entry per row
        return [_to_sqlite_params(row) for row in params]
    if isinstance(params, Mapping):
        return {key: to_sqlite_value(val) for key, val in params.items()}
    return tuple(to_sqlite_value(val) for val in params)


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

    @event.listens_for(engine.sync_engine, "reset")
    def _on_reset(dbapi_conn: Any, record: Any, _state: Any) -> None:
        # If this fails, SQLAlchemy closes the connection instead of handing it out again.
        if record.info.pop(_QUERY_ONLY, False):
            dbapi_conn.cursor().execute("PRAGMA query_only = OFF")

    @event.listens_for(engine.sync_engine, "begin")
    def _on_begin(conn: Any) -> None:
        if conn.get_execution_options().get("isolation_level") == "AUTOCOMMIT":
            return
        # Explicit BEGIN enables transactional DDL in SQLite.
        conn.exec_driver_sql(conn.get_execution_options().get(_BEGIN_OPTION, "BEGIN"))

    @event.listens_for(engine.sync_engine, "before_cursor_execute", retval=True)
    def _on_execute(
        _conn: Any, _cursor: Any, statement: str, params: Any, _context: Any, _many: bool
    ) -> tuple[str, Any]:
        # The driver has no dates or decimals. Converting them here covers raw SQL too.
        return statement, _to_sqlite_params(params)
