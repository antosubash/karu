"""DB handle managing primary/replica engines, transactions, retries, and SQL helpers."""

from __future__ import annotations

import contextlib
import itertools
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from karu._internal.protocols import NoOpTracer
from karu.db._sqlite import begin_as_writer, finish_even_if_cancelled
from karu.db.cursor import open_db_cursor
from karu.db.dialect import Dialect
from karu.db.engine import (
    coerce_sql,
    exec_stmt,
    execute_standalone,
    fetch_all,
    fetch_scalar,
    is_db_exc,
    open_connection,
)
from karu.db.errors import (
    DBError,
    MultipleRowsError,
    NotFoundError,
    is_database_away,
    translate_db_error,
)
from karu.db.registry import TableRegistry
from karu.db.tx import (
    TransactionScope,
    get_db_tx,
    is_writer_forced,
    mark_sticky,
    open_root_tx,
    open_savepoint,
    run_in_tx,
)
from karu.db.types import (
    ExecResult,
    QueryListener,
    RawExpr,
    TransactionObserver,
    emit_query_event,
)
from karu.tracing.context import active_tracer, extract_sql_operation

__all__ = ["DB"]


class DB:
    """Async SQLAlchemy Core database handle with replicas, savepoints, and retry guards."""

    def __init__(
        self,
        primary_engine: AsyncEngine,
        dialect: Dialect,
        *,
        read_engines: Sequence[AsyncEngine] = (),
        sticky: bool = True,
        listeners: Sequence[QueryListener] = (),
        observers: Sequence[TransactionObserver] = (),
        replica_cooldown: float = 30.0,
    ) -> None:
        self.primary_engine = primary_engine
        self._all_read_engines: tuple[AsyncEngine, ...] = tuple(read_engines)
        self.read_engines: tuple[AsyncEngine, ...] = self._all_read_engines
        self.dialect = dialect
        self.sticky = sticky
        self.identity: str = uuid.uuid4().hex
        self.registry = TableRegistry()
        self._replica_idx = itertools.count()
        self._replica_cooldown: float = max(0.0, float(replica_cooldown))
        self._replica_unhealthy_until: dict[int, float] = {}
        self._listeners: list[QueryListener] = list(listeners)
        self._observers: list[TransactionObserver] = list(observers)
        self._karu_migrated: bool = False
        self._declared_kinds: dict[str, dict[str, Any]] = {}
        self._declared_version: int | None = None

    def strip_replicas(self) -> DB:
        """Drop read replicas so all reads route to the primary connection."""
        self.read_engines = ()
        self._replica_unhealthy_until.clear()
        return self

    def forget_column_types(self) -> None:
        """Read declared column types again, after a schema change."""
        self._declared_kinds.clear()

    def use_writer(self) -> None:
        """Pin subsequent reads in the active UnitScope to the primary (writer) engine."""
        mark_sticky(self.identity)

    def on_query(self, listener: QueryListener) -> None:
        self._listeners.append(listener)

    def observe(self, observer: TransactionObserver) -> None:
        self._observers.append(observer)

    def table(self, name: str) -> Any:
        from karu.db.query import Query

        return Query(db=self, table_name=name)

    def active_tx(self) -> TransactionScope | None:
        tx = get_db_tx(self.identity)
        return tx if isinstance(tx, TransactionScope) else None

    def in_transaction(self) -> bool:
        return self.active_tx() is not None

    def _mark_replica_unhealthy(self, engine: AsyncEngine) -> None:
        if self._replica_cooldown <= 0:
            return
        for idx, candidate in enumerate(self.read_engines):
            if candidate is engine:
                self._replica_unhealthy_until[idx] = time.monotonic() + self._replica_cooldown
                break

    def _select_engine(self, *, is_write: bool, force_writer: bool) -> tuple[AsyncEngine, bool]:
        if is_write or force_writer or not self.read_engines or is_writer_forced(self.identity):
            return self.primary_engine, False
        n = len(self.read_engines)
        start = next(self._replica_idx) % n
        if not self._replica_unhealthy_until:
            return self.read_engines[start], True
        now = time.monotonic()
        for offset in range(n):
            idx = (start + offset) % n
            until = self._replica_unhealthy_until.get(idx)
            if until is None or now >= until:
                self._replica_unhealthy_until.pop(idx, None)
                return self.read_engines[idx], True
        return self.primary_engine, False

    def _emit(self, sql: Any, params: Any, start: float, **kw: Any) -> None:
        emit_query_event(self._listeners, sql, params, start, self.dialect.name, **kw)

    def _raise_mapped(self, exc: BaseException) -> None:
        """Raise a driver error as a ``DBError``, and anything else as it is."""
        if isinstance(exc, DBError) or not is_db_exc(exc):
            raise exc
        raise translate_db_error(exc, self.dialect.name) from exc

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncGenerator[TransactionScope]:
        existing = self.active_tx()
        if existing is not None:
            async with open_savepoint(existing) as tx:
                yield tx
            return
        conn = await open_connection(self.primary_engine, self.dialect.name)
        async with self._root_transaction(conn, conn.close) as tx:
            yield tx

    @contextlib.asynccontextmanager
    async def session(self, *, read_only: bool = False) -> AsyncGenerator[AsyncSession]:
        """Open a SQLAlchemy session for one transaction.

        It joins the open transaction, as a savepoint, or starts one. It is committed when the
        block ends and rolled back when the block raises. ``read_only=True`` makes the
        database refuse changes. When no transaction is open, it may read from a replica and
        doesn't lock SQLite.
        """
        from karu.db._session import open_session  # karu.orm imports karu.db

        async with open_session(self, read_only=read_only) as session:
            yield session

    @contextlib.asynccontextmanager
    async def sqlite_transaction_without_foreign_keys(self) -> AsyncGenerator[TransactionScope]:
        """Open a root transaction on a connection that doesn't enforce foreign keys."""
        conn = await open_connection(self.primary_engine, self.dialect.name)
        # Sent to the driver: SQLite ignores this pragma inside a transaction, which any
        # statement on ``conn`` would begin.
        driver: Any = (await conn.get_raw_connection()).driver_connection

        async def restore() -> None:
            try:
                if driver.in_transaction:  # the commit failed, and the pragma needs none
                    await driver.rollback()
                await driver.execute("PRAGMA foreign_keys = ON")
            except BaseException as exc:
                await conn.invalidate(exc)
                if not isinstance(exc, Exception):
                    raise
                # Otherwise the connection was closed, as after a cancelled statement.
            finally:
                await conn.close()

        async def release() -> None:
            # Or the pool gets a connection without the checks.
            await finish_even_if_cancelled(restore())

        try:
            await driver.execute("PRAGMA foreign_keys = OFF")
        except BaseException:
            await release()
            raise
        async with self._root_transaction(conn, release) as tx:
            yield tx

    @contextlib.asynccontextmanager
    async def _root_transaction(
        self, conn: AsyncConnection, release: Callable[[], Awaitable[None]]
    ) -> AsyncGenerator[TransactionScope]:
        async with open_root_tx(self, await begin_as_writer(conn), release) as tx:
            yield tx

    async def _open_with_replica_fallback[T](
        self,
        opener: Callable[[AsyncEngine], Awaitable[T]],
        *,
        force_writer: bool = False,
    ) -> tuple[T, bool]:
        """Open a read resource on a replica, falling back to primary on connection loss."""
        engine, is_replica = self._select_engine(is_write=False, force_writer=force_writer)
        try:
            return await opener(engine), is_replica
        except Exception as exc:
            if not is_replica or not is_database_away(exc):
                raise
            self._mark_replica_unhealthy(engine)
            return await opener(self.primary_engine), False

    async def _execute_standalone[T](
        self,
        fn: Callable[[AsyncConnection], Awaitable[T]],
        *,
        sql_hint: Any,
        params_hint: Any,
        is_write: bool,
        force_writer: bool,
        retry: bool,
        undo_on_error: bool,
    ) -> T:
        engine, is_replica = self._select_engine(is_write=is_write, force_writer=force_writer)
        try:
            return await execute_standalone(
                self,
                engine,
                fn,
                sql_hint=sql_hint,
                params_hint=params_hint,
                is_write=is_write,
                is_replica=is_replica,
                retry=retry,
                undo_on_error=undo_on_error,
            )
        except Exception as exc:
            if not is_replica or not is_database_away(exc):
                raise
            self._mark_replica_unhealthy(engine)
            return await execute_standalone(
                self,
                self.primary_engine,
                fn,
                sql_hint=sql_hint,
                params_hint=params_hint,
                is_write=is_write,
                is_replica=False,
                retry=retry,
                undo_on_error=undo_on_error,
            )

    async def _execute[T](
        self,
        fn: Callable[[AsyncConnection], Awaitable[T]],
        *,
        sql_hint: Any,
        params_hint: Any,
        is_write: bool,
        force_writer: bool = False,
        retry: bool = False,
        undo_on_error: bool = False,
        tx: TransactionScope | None = None,
    ) -> T:
        if is_write and self.sticky:
            mark_sticky(self.identity)
        tracer = active_tracer()
        if isinstance(tracer, NoOpTracer):
            active = tx or self.active_tx()
            if active is not None:
                return await run_in_tx(
                    active,
                    fn,
                    sql_hint=sql_hint,
                    params_hint=params_hint,
                    is_write=is_write,
                    undo_on_error=undo_on_error,
                )
            return await self._execute_standalone(
                fn,
                sql_hint=sql_hint,
                params_hint=params_hint,
                is_write=is_write,
                force_writer=force_writer,
                retry=retry,
                undo_on_error=undo_on_error,
            )
        async with tracer.start_span(
            "db.query",
            {
                "db.system": self.dialect.name,
                "db.operation": extract_sql_operation(str(sql_hint)),
            },
        ) as span:
            try:
                active = tx or self.active_tx()
                if active is not None:
                    return await run_in_tx(
                        active,
                        fn,
                        sql_hint=sql_hint,
                        params_hint=params_hint,
                        is_write=is_write,
                        undo_on_error=undo_on_error,
                    )
                return await self._execute_standalone(
                    fn,
                    sql_hint=sql_hint,
                    params_hint=params_hint,
                    is_write=is_write,
                    force_writer=force_writer,
                    retry=retry,
                    undo_on_error=undo_on_error,
                )
            except BaseException as exc:
                if span is not None:
                    span.record_exception(exc)
                raise

    async def _run_read[T](
        self,
        fn: Callable[[AsyncConnection], Awaitable[T]],
        *,
        sql_hint: Any,
        params_hint: Any = None,
        force_writer: bool = False,
        retry_safe: bool = False,
    ) -> T:
        """Run ``fn(conn)`` as a read. ``sql_hint`` is SQL or a statement, for query listeners."""
        return await self._execute(
            fn,
            sql_hint=sql_hint,
            params_hint=params_hint,
            is_write=False,
            force_writer=force_writer,
            retry=retry_safe,
        )

    async def _run_write[T](
        self,
        fn: Callable[[AsyncConnection], Awaitable[T]],
        *,
        sql_hint: Any,
        params_hint: Any = None,
        idempotent: bool = False,
        undo_on_error: bool = False,
    ) -> T:
        """Run ``fn(conn)`` as a write; pass ``undo_on_error`` if it sends several statements."""
        return await self._execute(
            fn,
            sql_hint=sql_hint,
            params_hint=params_hint,
            is_write=True,
            retry=idempotent,
            undo_on_error=undo_on_error,
        )

    async def select(
        self,
        sql: str | RawExpr,
        params: Mapping[str, Any] | None = None,
        *,
        force_writer: bool = False,
        retry_safe: bool = False,
    ) -> list[dict[str, Any]]:
        stmt, bound = coerce_sql(sql, params, self.dialect.name)
        return await self._run_read(
            lambda c: fetch_all(c, stmt, bound),
            sql_hint=stmt,
            params_hint=bound,
            force_writer=force_writer,
            retry_safe=retry_safe,
        )

    async def select_one(
        self,
        sql: str | RawExpr,
        params: Mapping[str, Any] | None = None,
        *,
        force_writer: bool = False,
        retry_safe: bool = False,
    ) -> dict[str, Any]:
        rows = await self.select(sql, params, force_writer=force_writer, retry_safe=retry_safe)
        if not rows:
            raise NotFoundError("Query returned no rows.")
        if len(rows) > 1:
            raise MultipleRowsError(f"Query returned {len(rows)} rows; expected 1.")
        return rows[0]

    async def select_first(
        self,
        sql: str | RawExpr,
        params: Mapping[str, Any] | None = None,
        *,
        force_writer: bool = False,
        retry_safe: bool = False,
    ) -> dict[str, Any] | None:
        rows = await self.select(sql, params, force_writer=force_writer, retry_safe=retry_safe)
        return rows[0] if rows else None

    async def scalar(
        self,
        sql: str | RawExpr,
        params: Mapping[str, Any] | None = None,
        *,
        force_writer: bool = False,
        retry_safe: bool = False,
    ) -> Any:
        stmt, bound = coerce_sql(sql, params, self.dialect.name)
        return await self._run_read(
            lambda c: fetch_scalar(c, stmt, bound),
            sql_hint=stmt,
            params_hint=bound,
            force_writer=force_writer,
            retry_safe=retry_safe,
        )

    async def exec(
        self,
        sql: str | RawExpr,
        params: Mapping[str, Any] | None = None,
        *,
        idempotent: bool = False,
    ) -> ExecResult:
        stmt, bound = coerce_sql(sql, params, self.dialect.name)
        return await self._run_write(
            lambda c: exec_stmt(c, stmt, bound),
            sql_hint=stmt,
            params_hint=bound,
            idempotent=idempotent,
        )

    @contextlib.asynccontextmanager
    async def cursor(
        self,
        sql: str | RawExpr | Any,
        params: Mapping[str, Any] | None = None,
        *,
        force_writer: bool = False,
        retry_safe: bool = False,
    ) -> AsyncGenerator[AsyncIterator[dict[str, Any]]]:
        async with open_db_cursor(
            self, sql, params, force_writer=force_writer, retry_safe=retry_safe
        ) as it:
            yield it

    async def close(self) -> None:
        await self.primary_engine.dispose()
        for replica in self._all_read_engines:
            await replica.dispose()
