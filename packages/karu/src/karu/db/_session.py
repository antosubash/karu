"""SQLAlchemy sessions that share Karu's transactions, replicas and error types."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from typing import Any, cast
from urllib.parse import unquote

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session, SessionTransaction
from sqlalchemy.util import await_only

from karu.db._session_events import watch_session
from karu.db._sqlite import begin_as_reader, is_sqlite_memory
from karu.db.engine import open_connection
from karu.db.errors import DBError
from karu.db.tx import TransactionScope

__all__ = ["open_session"]


class _RolledBackError(Exception):
    """The app called ``session.rollback()``, so undo the transaction without an error."""


class _KaruSession(Session):
    """Makes its savepoints cover the query builder and ``after_commit`` callbacks too."""

    def __init__(self, *, scope: TransactionScope, read_only: bool, **kw: Any) -> None:
        super().__init__(**kw)
        self.scope = scope
        self.read_only = read_only
        self.savepoints: set[SessionTransaction] = set()
        self.committed: set[SessionTransaction] = set()

    def begin_nested(self) -> SessionTransaction:
        nested = super().begin_nested()
        self.connection()  # SQLAlchemy would send the SAVEPOINT with the next statement
        self.scope.push_level()
        self.savepoints.add(nested)
        await_only(self.scope.notify_savepoint())
        return nested

    def refuse_write(self) -> None:
        if self.read_only:
            raise DBError("This session is read-only. Open it with `db.session()` to change data.")


@event.listens_for(_KaruSession, "before_flush")
def _on_flush(session: _KaruSession, _context: Any, _instances: Any) -> None:
    session.refuse_write()


@event.listens_for(_KaruSession, "do_orm_execute")
def _on_execute(state: ORMExecuteState) -> None:
    if state.is_insert or state.is_update or state.is_delete:
        cast(_KaruSession, state.session).refuse_write()


@event.listens_for(_KaruSession, "after_commit")
def _on_commit(session: _KaruSession) -> None:
    transaction = session.get_nested_transaction() or session.get_transaction()
    if transaction is not None:
        session.committed.add(transaction)


@event.listens_for(_KaruSession, "after_rollback")
def _on_rollback(session: _KaruSession) -> None:
    # A failed flush undoes the savepoint before its block ends. Until then, the query builder
    # would change the outer transaction instead.
    if session.get_nested_transaction() in session.savepoints:
        session.scope.savepoint_undone = True


@event.listens_for(_KaruSession, "after_transaction_end")
def _on_end(session: _KaruSession, transaction: SessionTransaction) -> None:
    if transaction not in session.savepoints:
        return
    session.savepoints.remove(transaction)
    session.scope.savepoint_undone = False
    if transaction in session.committed:
        session.scope.pop_commit()
        await_only(session.scope.notify_release())
    else:
        session.scope.pop_rollback()
        session.scope.db.forget_column_types()
        await_only(session.scope.notify_rollback())


@contextlib.asynccontextmanager
async def open_session(db: Any, *, read_only: bool) -> AsyncGenerator[AsyncSession]:
    """Yield a session in the open transaction, or in one of its own."""
    # An in-memory SQLite database has one connection, so its sessions always share it.
    if (
        read_only
        and db.active_tx() is None
        and not is_sqlite_memory(unquote(str(db.primary_engine.url)))
    ):
        opened = _read_connection(db)
    else:
        opened = db.transaction()
    with contextlib.suppress(_RolledBackError):
        async with opened as tx, _bind(tx, read_only=read_only) as session:
            yield session


@contextlib.asynccontextmanager
async def _read_connection(db: Any) -> AsyncGenerator[TransactionScope]:
    engine, is_replica = db._select_engine(is_write=False, force_writer=False)
    conn = await open_connection(engine, db.dialect.name)
    try:
        yield TransactionScope(db, await begin_as_reader(conn), is_replica=is_replica)
    except BaseException as exc:
        db._raise_mapped(exc)
    finally:
        await conn.close()


@contextlib.asynccontextmanager
async def _bind(tx: TransactionScope, *, read_only: bool) -> AsyncGenerator[AsyncSession]:
    session = AsyncSession(
        bind=tx.conn,
        sync_session_class=_KaruSession,
        scope=tx,
        read_only=read_only,
        # Objects stay usable after the block, where nothing could load them again.
        expire_on_commit=False,
        # Inside a savepoint, a failed session must not undo the outer transaction.
        join_transaction_mode="conditional_savepoint",
    )
    with watch_session(tx):
        async with session, session.begin():
            # Join the transaction here, not in a savepoint that a later statement may be in.
            await session.connection()
            karu_session: Any = session.sync_session
            root = karu_session.get_transaction()
            yield session
            if session.in_transaction():
                await session.commit()  # raises if a failed statement undid the transaction
        if root not in karu_session.committed:
            raise _RolledBackError
