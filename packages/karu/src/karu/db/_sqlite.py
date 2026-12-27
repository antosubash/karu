"""SQLite engine helpers: in-memory detection, connect/begin events, shared-connection pool."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Mapping
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from karu._internal.strings import lower_text
from karu.db._decimal import DecimalSQLiteCompiler, fit_expressions
from karu.db.types import to_sqlite_value

__all__ = [
    "MEMORY_POOL_TIMEOUT",
    "begin_as_writer",
    "configure_sqlite_events",
    "finish_even_if_cancelled",
    "is_sqlite_memory",
    "skip_sqlite_begin",
]

MEMORY_POOL_TIMEOUT = 30.0

_BEGIN_OPTION = "karu_sqlite_begin"


async def begin_as_writer(conn: AsyncConnection) -> AsyncConnection:
    """Make the next transaction on ``conn`` take SQLite's write lock when it begins.

    SQLite refuses, without waiting, to turn an outdated read into a write. Other databases ignore
    the option.
    """
    return await conn.execution_options(**{_BEGIN_OPTION: "BEGIN IMMEDIATE"})


async def skip_sqlite_begin(conn: AsyncConnection) -> AsyncConnection:
    """Skip explicit ``BEGIN`` for a single standalone read-only SQLite statement."""
    if not hasattr(conn, "execution_options"):
        return conn
    return await conn.execution_options(**{_BEGIN_OPTION: None})


async def finish_even_if_cancelled(cleanup: Coroutine[Any, Any, None]) -> None:
    """Wait for ``cleanup`` to end, and only then raise a cancellation that arrived meanwhile."""
    task, cancelled = asyncio.create_task(cleanup), None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        raise cancelled
    task.result()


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
    return None if value is None else lower_text(str(value))


class _SQLiteCompiler(DecimalSQLiteCompiler):
    """Ignore case in ``icontains()``, ``ilike()`` and the like for every letter.

    SQLite's own ``lower()`` stays as it is, because an index on it would no longer match its rows.
    """

    def visit_ilike_case_insensitive_operand(self, element: Any, **kw: Any) -> str:
        if self.statement is None:  # An index or rule in the schema, which other programs use too.
            return super().visit_ilike_case_insensitive_operand(element, **kw)
        return f"karu_lower({self.process(element.element, **kw)})"


def configure_sqlite_events(engine: AsyncEngine, *, memory: bool) -> None:
    engine.sync_engine.dialect.statement_compiler = _SQLiteCompiler

    @event.listens_for(engine.sync_engine, "before_execute", retval=True)
    def _on_statement(
        _conn: Any, statement: Any, many: Any, params: Any, _options: Any
    ) -> tuple[Any, Any, Any]:
        return fit_expressions(statement), many, params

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
                cursor.execute("PRAGMA busy_timeout = 5000")
                cursor.execute("PRAGMA journal_mode = WAL")
                cursor.execute("PRAGMA synchronous = NORMAL")
        finally:
            cursor.close()

    @event.listens_for(engine.sync_engine, "begin")
    def _on_begin(conn: Any) -> None:
        if conn.get_execution_options().get("isolation_level") == "AUTOCOMMIT":
            return
        begin_sql = conn.get_execution_options().get(_BEGIN_OPTION, "BEGIN")
        if begin_sql is None:
            return
        # Explicit BEGIN enables transactional DDL in SQLite.
        conn.exec_driver_sql(begin_sql)

    @event.listens_for(engine.sync_engine, "before_cursor_execute", retval=True)
    def _on_execute(
        _conn: Any, _cursor: Any, statement: str, params: Any, _context: Any, _many: bool
    ) -> tuple[str, Any]:
        # The driver has no dates or decimals. Converting them here covers raw SQL too.
        return statement, _to_sqlite_params(params)
