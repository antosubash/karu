"""Run the statements of a SQLAlchemy session through Karu's guard, listeners and tracer.

A session sends its statements straight to the connection. These hooks on the engine send them
through ``DB._execute`` instead, like the statements of the query builder.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.util import await_only

from karu.db._tenants import check_tenants, refuse_unlimited
from karu.db.errors import translate_db_error
from karu.db.tx import TransactionScope
from karu.db.tx_context import mark_sticky, needs_statement_savepoint, statement_in_tx
from karu.tracing.context import NoOpTracer, active_tracer, extract_sql_operation

__all__ = ["configure_session_events", "watch_session"]

_SESSION_OPTION = "karu_session"
_TRANSACTION = frozenset({"BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE"})
_READS = frozenset({"SELECT", "VALUES", "SHOW", "PRAGMA"})
_WRITE_WORDS = re.compile(r"\b(?:INSERT|UPDATE|DELETE|MERGE|REPLACE)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _Watched:
    db: Any
    tx: TransactionScope


def _is_write(sql: str) -> bool:
    """Guess whether to read from the primary from now on. A wrong yes only costs a replica read."""
    sql = sql.lstrip("( \n")
    operation = extract_sql_operation(sql)
    if operation in ("WITH", "EXPLAIN"):
        return _WRITE_WORDS.search(sql) is not None
    return operation not in _READS


@contextlib.contextmanager
def watch_session(tx: TransactionScope) -> Generator[None]:
    """Watch the statements that a session sends on the connection of ``tx``."""
    conn: Any = tx.conn.sync_connection
    before = conn.get_execution_options().get(_SESSION_OPTION)
    conn.execution_options(**{_SESSION_OPTION: _Watched(tx.db, tx)})
    try:
        yield
    finally:
        conn.execution_options(**{_SESSION_OPTION: before})


def _run(cursor: Any, statement: str, params: Any, context: Any, method: str) -> bool:
    watched = context.root_connection.get_execution_options().get(_SESSION_OPTION)
    if (
        watched is None
        or watched.tx.is_busy_here()  # the query builder's, which already went this way
        or extract_sql_operation(statement) in _TRANSACTION
    ):
        return False  # SQLAlchemy runs it
    args = (cursor, statement) if method == "do_execute_no_params" else (cursor, statement, params)
    send = getattr(context.dialect, method)
    db, tx, is_write = watched.db, watched.tx, _is_write(statement)
    if isinstance(active_tracer(), NoOpTracer) and not (
        tx.as_committed or needs_statement_savepoint(tx)
    ):
        # Nothing here has to wait, so save the way through asynchronous code and back.
        if is_write and db.sticky:
            mark_sticky(db.identity)
        with statement_in_tx(tx, sql_hint=statement, params_hint=params, is_write=is_write):
            send(*args, context=context)
        return True
    await_only(
        db._execute(
            lambda conn: conn.run_sync(lambda _: send(*args, context=context)),
            sql_hint=statement,
            params_hint=params,
            is_write=is_write,
            tx=tx,
        )
    )
    return True


def configure_session_events(engine: AsyncEngine) -> None:
    """Listen on ``engine``. Connections that no session uses are left alone."""
    check_tenants(engine)

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _before_execute(
        _conn: Any, _cursor: Any, _statement: str, _params: Any, context: Any, _many: bool
    ) -> None:
        refuse_unlimited(context)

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
        if conn is None or not isinstance(error, SQLAlchemyError):
            return None
        if conn.get_execution_options().get(_SESSION_OPTION) is None:
            return None
        return translate_db_error(error, context.dialect.name)
