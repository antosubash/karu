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
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.util import await_only

from karu.db.errors import DBError, translate_db_error
from karu.db.tx import TransactionScope
from karu.tracing.context import extract_sql_operation

__all__ = ["configure_session_events", "restore_watch", "watch"]

_SESSION_OPTION = "karu_session"
_TRANSACTION = frozenset({"BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE"})
_READS = frozenset({"SELECT", "VALUES", "SHOW", "PRAGMA"})
_MAY_WRITE = frozenset({"WITH", "EXPLAIN"})
_WRITE_RE = re.compile(
    r"\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|MERGE\s+INTO|DELETE\s+FROM"
    r"|UPDATE\s.+?\sSET)\b",
    re.IGNORECASE | re.DOTALL,
)
_QUOTED_RE = re.compile(
    r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|/\*.*?\*/|\$(\w*)\$.*?\$\1\$""", re.DOTALL
)


@dataclass(frozen=True, slots=True)
class _Watched:
    db: Any
    tx: TransactionScope
    read_only: bool


def _is_write(sql: str) -> bool:
    sql = sql.lstrip("( \n")
    operation = extract_sql_operation(sql)
    if operation in _MAY_WRITE:
        return _WRITE_RE.search(_QUOTED_RE.sub(" x ", sql)) is not None
    return operation not in _READS


def watch(tx: TransactionScope, *, read_only: bool) -> None:
    """Watch what is sent on the connection of ``tx`` from now on."""
    conn: Any = tx.conn.sync_connection
    conn.execution_options(**{_SESSION_OPTION: _Watched(tx.db, tx, read_only)})


@contextlib.contextmanager
def restore_watch(tx: TransactionScope) -> Generator[None]:
    """Give the connection back to the outer session, or to none, when the block ends."""
    conn: Any = tx.conn.sync_connection
    before = conn.get_execution_options().get(_SESSION_OPTION)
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
    is_write = _is_write(statement)
    if is_write and watched.read_only:
        raise DBError("This session is read-only. Open it with `db.session()` to change data.")
    args = (cursor, statement) if method == "do_execute_no_params" else (cursor, statement, params)
    send = getattr(context.dialect, method)
    await_only(
        watched.db._execute(
            lambda conn: conn.run_sync(lambda _: send(*args, context=context)),
            sql_hint=statement,
            params_hint=params,
            is_write=is_write,
            tx=watched.tx,
        )
    )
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
        if conn is None or error is None:
            return None
        if conn.get_execution_options().get(_SESSION_OPTION) is None:
            return None
        return translate_db_error(error, context.dialect.name)
