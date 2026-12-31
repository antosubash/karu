"""SQLAlchemy sessions that share Karu's transactions, replicas and error types."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import unquote

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction
from sqlalchemy.util import await_only

from karu.db._session_events import watch_session
from karu.db._sqlite import finish_even_if_cancelled, is_sqlite_memory, skip_sqlite_begin
from karu.db.engine import open_connection
from karu.db.tx import TransactionScope
from karu.orm.session import ModelSession

__all__ = ["open_session"]


class _RolledBackError(Exception):
    """The app called ``session.rollback()``, so undo the transaction without an error."""


class _KaruSession(ModelSession):
    """Makes its savepoints cover the query builder and ``after_commit`` callbacks too."""

    def __init__(
        self, *, scope: TransactionScope, autocommit_readonly: bool = False, **kw: Any
    ) -> None:
        super().__init__(**kw)
        self.scope = scope
        self.autocommit_readonly = autocommit_readonly
        self._explicit_tx_started = False
        self.savepoints: set[SessionTransaction] = set()
        self.committed: set[SessionTransaction] = set()

    def begin_nested(self) -> SessionTransaction:
        if self.autocommit_readonly and not self._explicit_tx_started:
            conn = self.connection()
            if conn.dialect.name == "postgresql":
                # PostgreSQL requires a transaction block before SAVEPOINT.
                conn.exec_driver_sql("BEGIN")
                self._explicit_tx_started = True
        nested = super().begin_nested()
        self.connection()  # SQLAlchemy would send the SAVEPOINT with the next statement
        self.scope.push_level()
        self.savepoints.add(nested)
        await_only(self.scope.notify_savepoint())
        return nested


@event.listens_for(_KaruSession, "after_commit")
def _on_commit(session: _KaruSession) -> None:
    transaction = session.get_nested_transaction() or session.get_transaction()
    if transaction is not None:
        session.committed.add(transaction)


@event.listens_for(_KaruSession, "after_rollback")
def _on_rollback(session: _KaruSession) -> None:
    # A failed flush undoes the savepoint before its block ends. Until then, the query builder
    # would change the outer transaction instead.
    nested = session.get_nested_transaction()
    if nested in session.savepoints:
        session.scope.undone_savepoints.add(nested)


@event.listens_for(_KaruSession, "after_transaction_end")
def _on_end(session: _KaruSession, transaction: SessionTransaction) -> None:
    if transaction not in session.savepoints:
        return
    session.savepoints.remove(transaction)
    session.scope.undone_savepoints.discard(transaction)
    if transaction in session.committed:
        session.scope.pop_commit()
        await_only(session.scope.notify_release())
    else:
        session.scope.pop_rollback()
        session.scope.db.forget_column_types()
        await_only(session.scope.notify_rollback())


@contextlib.asynccontextmanager
async def open_session(
    db: Any, *, read_only: bool, enforce_readonly: bool = True
) -> AsyncGenerator[AsyncSession]:
    """Yield a session in the open transaction, or in one of its own."""
    # An in-memory SQLite database has one connection, so its sessions always share it.
    fresh_read = (
        read_only
        and db.active_tx() is None
        and not is_sqlite_memory(unquote(str(db.primary_engine.url)))
    )
    if fresh_read:
        async with (
            _read_connection(db, enforce_readonly=enforce_readonly) as tx,
            _bind_readonly(tx) as session,
        ):
            yield session
        return

    with contextlib.suppress(_RolledBackError):
        async with (
            db.transaction() as tx,
            _refuse_writes(tx) if (read_only and enforce_readonly) else contextlib.nullcontext(),
            _bind(tx) as session,
        ):
            yield session


@contextlib.asynccontextmanager
async def _read_connection(
    db: Any, *, enforce_readonly: bool = True
) -> AsyncGenerator[TransactionScope]:
    engine, is_replica = db._select_engine(is_write=False, force_writer=False)
    conn = await open_connection(engine, db.dialect.name, read_only=enforce_readonly)
    try:
        if db.dialect.name == "postgresql" and hasattr(conn, "execution_options"):
            tx_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        elif db.dialect.name == "sqlite":
            tx_conn = await skip_sqlite_begin(conn)
        else:
            tx_conn = conn
        yield TransactionScope(db, tx_conn, is_replica=is_replica)
    except BaseException as exc:
        db._raise_mapped(exc)
    finally:
        await conn.close()


@contextlib.asynccontextmanager
async def _refuse_writes(tx: TransactionScope) -> AsyncGenerator[None]:
    """Let the database refuse every change on this connection until the block ends."""
    conn = tx.conn
    if conn.dialect.name == "postgresql":
        with tx.acquire_guard():
            # The transaction or savepoint of this block takes the setting with it when it ends.
            await conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        yield
        return
    # Sent to the driver: SQLAlchemy refuses statements once an error undid the transaction.
    driver: Any = (await conn.get_raw_connection()).driver_connection

    async def allow_writes() -> None:
        if already != (0,) or conn.invalidated:
            return
        try:
            await driver.execute("PRAGMA query_only = OFF")
        except Exception as exc:
            await conn.invalidate(exc)  # or its next user could not write
            raise

    already = await (await driver.execute("PRAGMA query_only")).fetchone()
    try:
        await driver.execute("PRAGMA query_only = ON")
        yield
    finally:
        await finish_even_if_cancelled(allow_writes())


def _join(session: Session) -> SessionTransaction:
    """Begin the session's transaction.

    ``_join`` and ``_commit`` do in one switch to SQLAlchemy's synchronous code what ``async with
    session, session.begin()`` does in five. The switches cost more than the work.
    """
    transaction = session.begin()
    transaction.__enter__()
    # Join Karu's transaction here, not in a savepoint that a later statement may be in.
    session.connection()
    return transaction


def _commit(session: Session, transaction: SessionTransaction) -> None:
    with contextlib.ExitStack() as stack:
        stack.push(transaction)
        if session.in_transaction():
            session.commit()  # raises if a failed statement undid the transaction


async def _rollback_explicit(conn: Any) -> None:
    if conn.invalidated:
        return
    try:
        await conn.exec_driver_sql("ROLLBACK")
    except BaseException as exc:
        with contextlib.suppress(Exception):
            await conn.invalidate(exc)
        if not isinstance(exc, Exception):
            raise


@contextlib.asynccontextmanager
async def _bind_readonly(tx: TransactionScope) -> AsyncGenerator[AsyncSession]:
    """Bind a session to a pooled read-only autocommit connection without BEGIN/COMMIT."""
    session = AsyncSession(
        bind=tx.conn,
        sync_session_class=_KaruSession,
        scope=tx,
        autocommit_readonly=True,
        expire_on_commit=False,
        autoflush=False,
    )
    karu_session: Any = session.sync_session
    with watch_session(tx):
        try:
            yield session
            # If the caller staged ORM writes inside a read-only session, flush so the database
            # refuses them with a read-only DBError just like a transactional read-only session.
            if karu_session.new or karu_session.dirty or karu_session.deleted:
                await session.flush()
        finally:
            try:
                if karu_session._explicit_tx_started:
                    await finish_even_if_cancelled(_rollback_explicit(tx.conn))
                    karu_session._explicit_tx_started = False
            finally:
                if tx.conn.in_transaction():
                    await finish_even_if_cancelled(session.close())
                else:
                    karu_session.close()


@contextlib.asynccontextmanager
async def _bind(tx: TransactionScope) -> AsyncGenerator[AsyncSession]:
    session = AsyncSession(
        bind=tx.conn,
        sync_session_class=_KaruSession,
        scope=tx,
        # Objects stay usable after the block, where nothing could load them again.
        expire_on_commit=False,
        # Inside a savepoint, a failed session must not undo the outer transaction.
        join_transaction_mode="conditional_savepoint",
    )
    karu_session: Any = session.sync_session
    with watch_session(tx):
        try:
            transaction = await session.run_sync(_join)
            try:
                yield session
            except BaseException as exc:
                error = exc  # Python forgets ``exc`` when this block ends
                await session.run_sync(
                    lambda _: transaction.__exit__(type(error), error, error.__traceback__)
                )
                raise
            await session.run_sync(_commit, transaction)
        finally:
            if session.in_transaction():  # a cancelled rollback, or one that failed
                await finish_even_if_cancelled(session.close())
            else:
                karu_session.close()  # sends nothing
        if transaction not in karu_session.committed:
            raise _RolledBackError
