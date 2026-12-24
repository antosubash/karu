"""SQLAlchemy sessions that share Karu's transactions, replicas and error types."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import unquote

from sqlalchemy import TextClause, event
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session

from karu.db._session_events import is_write_sql, watch_session
from karu.db._sqlite import is_sqlite_memory
from karu.db.engine import open_connection
from karu.db.errors import DBError
from karu.db.tx import TransactionScope

__all__ = ["open_session"]


class _ReadOnlySession(Session):
    """Refuses to write, so that a change can't get lost or reach a replica."""


def _refuse_write() -> None:
    raise DBError("This session is read-only. Open it with `db.session()` to change data.")


@event.listens_for(_ReadOnlySession, "before_flush")
def _on_flush(_session: Session, _context: Any, _instances: Any) -> None:
    _refuse_write()


@event.listens_for(_ReadOnlySession, "do_orm_execute")
def _on_execute(state: ORMExecuteState) -> None:
    statement = state.statement
    if isinstance(statement, TextClause):
        if is_write_sql(statement.text):
            _refuse_write()
    elif not state.is_select:
        _refuse_write()


@contextlib.asynccontextmanager
async def open_session(db: Any, *, read_only: bool) -> AsyncGenerator[AsyncSession]:
    """Yield a session in the open transaction, or in one of its own."""
    # An in-memory SQLite database has one connection, so its sessions always share it.
    if (
        read_only
        and db.active_tx() is None
        and not is_sqlite_memory(unquote(str(db.primary_engine.url)))
    ):
        async with _read_connection(db) as conn, _bind(conn, read_only=True) as session:
            yield session
        return
    async with db.transaction() as tx:
        conn = await watch_session(db, tx)
        async with _bind(conn, read_only=read_only) as session:
            yield session


@contextlib.asynccontextmanager
async def _read_connection(db: Any) -> AsyncGenerator[AsyncConnection]:
    engine, is_replica = db._select_engine(is_write=False, force_writer=False)
    conn = await open_connection(engine, db.dialect.name)
    try:
        yield await watch_session(db, TransactionScope(db, conn, is_replica=is_replica))
    except BaseException as exc:
        db._raise_mapped(exc)
    finally:
        await conn.close()


@contextlib.asynccontextmanager
async def _bind(conn: AsyncConnection, *, read_only: bool) -> AsyncGenerator[AsyncSession]:
    session = AsyncSession(
        bind=conn,
        sync_session_class=_ReadOnlySession if read_only else Session,
        # Objects stay usable after the block, where nothing could load them again.
        expire_on_commit=False,
        # Inside a savepoint, a failed session must not undo the outer transaction.
        join_transaction_mode="conditional_savepoint",
    )
    async with session, session.begin():
        yield session
