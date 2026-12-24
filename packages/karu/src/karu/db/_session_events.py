"""Run the statements of a SQLAlchemy session through Karu's guard, listeners and tracer.

A session sends its statements straight to the connection. These hooks on the engine send them
through ``DB._execute`` instead, like the statements of the query builder.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from karu.db.errors import translate_db_error
from karu.db.tx import TransactionScope
from karu.tracing.context import extract_sql_operation

__all__ = ["configure_session_events", "is_write_sql", "watch_session"]

_SESSION_OPTION = "karu_session"
_READS = frozenset({"SELECT", "WITH", "VALUES", "SHOW", "EXPLAIN", "PRAGMA"})
_TRANSACTION = frozenset({"BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE"})


@dataclass(frozen=True, slots=True)
class _Watched:
    db: Any
    tx: TransactionScope


def is_write_sql(sql: str) -> bool:
    """Return True unless raw SQL starts like a query."""
    return extract_sql_operation(sql) not in _READS


async def watch_session(db: Any, tx: TransactionScope) -> AsyncConnection:
    """Return the connection of ``tx``, ready for a session."""
    return await tx.conn.execution_options(**{_SESSION_OPTION: _Watched(db, tx)})


def _run(cursor: Any, statement: str, params: Any, context: Any, method: str) -> bool:
    watched = context.root_connection.get_execution_options().get(_SESSION_OPTION)
    if (
        watched is None
        or watched.tx.is_busy_here()  # the query builder's, which already went this way
        or extract_sql_operation(statement) in _TRANSACTION
    ):
        return False  # SQLAlchemy runs it
    if context.compiled is None or context.is_text:
        is_write = is_write_sql(statement)
    else:
        is_write = context.isinsert or context.isupdate or context.isdelete or context.isddl
    args = (cursor, statement) if method == "do_execute_no_params" else (cursor, statement, params)
    send = getattr(context.dialect, method)

    async def execute(_driver: Any) -> None:
        await watched.db._execute(
            lambda conn: conn.run_sync(lambda _: send(*args, context=context)),
            sql_hint=statement,
            params_hint=params,
            is_write=is_write,
            tx=watched.tx,
        )

    context.root_connection.connection.dbapi_connection.run_async(execute)
    return True


def configure_session_events(engine: AsyncEngine) -> None:
    """Listen on ``engine``. Connections that no session uses are left alone."""

    @event.listens_for(engine.sync_engine, "do_execute")
    def _execute(cursor: Any, statement: str, params: Any, context: Any) -> bool:
        return _run(cursor, statement, params, context, "do_execute")

    @event.listens_for(engine.sync_engine, "do_executemany")
    def _executemany(cursor: Any, statement: str, params: Any, context: Any) -> bool:
        return _run(cursor, statement, params, context, "do_executemany")

    @event.listens_for(engine.sync_engine, "do_execute_no_params")
    def _execute_no_params(cursor: Any, statement: str, context: Any) -> bool:
        return _run(cursor, statement, None, context, "do_execute_no_params")

    @event.listens_for(engine.sync_engine, "handle_error")
    def _on_error(context: ExceptionContext) -> BaseException | None:
        """Raise the same errors as the query builder, also where the app catches them."""
        conn, error = context.connection, context.sqlalchemy_exception
        if conn is None or error is None or _SESSION_OPTION not in conn.get_execution_options():
            return None
        return translate_db_error(error, context.dialect.name)
