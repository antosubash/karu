"""Async SQLAlchemy Core engine factory with SQLite WAL and IAM auth."""

from __future__ import annotations

import contextlib
import inspect
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from decimal import Decimal
from functools import lru_cache
from typing import Any
from urllib.parse import unquote

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import InvalidatePoolError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool

from karu.db._decimal import DecimalConnection
from karu.db._session_events import configure_session_events
from karu.db._sqlite import (
    MEMORY_POOL_TIMEOUT,
    begin_as_writer,
    configure_sqlite_events,
    is_sqlite_memory,
    skip_sqlite_begin,
)
from karu.db.dialect import VectorType, ensure_sqlite_parent_dir, normalize_db_url
from karu.db.errors import is_connection_lost, translate_db_error
from karu.db.types import ExecResult, RawExpr, to_db_value, to_sqlite_number

__all__ = [
    "PasswordProvider",
    "coerce_sql",
    "create_async_db_engine",
    "exec_stmt",
    "execute_standalone",
    "fetch_all",
    "fetch_scalar",
    "is_db_exc",
    "is_sqlite_memory",
    "open_connection",
    "open_cursor_stream",
    "rows_as_dicts",
    "stream_mappings",
]

type PasswordProvider = Callable[[], Awaitable[str] | str]


def _postgres_connector(
    password_provider: PasswordProvider | None,
) -> Callable[..., Awaitable[Any]]:
    """Return what opens the connections of a pool, each in the session time zone UTC.

    psycopg gives moments in the zone of the session. In another one than UTC, those at the
    ends of the calendar can be stored, but not read again.
    """

    async def connect(*args: Any, **kwargs: Any) -> Any:
        import psycopg

        if password_provider is not None:
            password = password_provider()
            kwargs["password"] = await password if inspect.isawaitable(password) else password
        conn = await psycopg.AsyncConnection.connect(*args, **kwargs)
        if conn.info.parameter_status("TimeZone") in _UTC_NAMES:
            return conn
        try:
            # Not a start-up parameter: older versions of PgBouncer refuse those in ``options``.
            # After SET, it keeps the zone of each client itself, also between transactions.
            autocommit = conn.autocommit
            await conn.set_autocommit(True)
            await conn.execute("SET TIME ZONE 'UTC'")
            await conn.set_autocommit(autocommit)
        except BaseException:
            await conn.close()
            raise
        return conn

    return connect


_UTC_NAMES = frozenset({"UTC", "Etc/UTC"})


IDLE_PRE_PING_SECONDS = 10.0


def _configure_idle_pre_ping(
    engine: AsyncEngine,
    *,
    idle_seconds: float = IDLE_PRE_PING_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Ping pooled connections on checkout only after they have sat idle for ``idle_seconds``."""
    sync_engine = engine.sync_engine
    dialect: Any = sync_engine.dialect

    @event.listens_for(sync_engine, "checkin")
    def _on_checkin(_dbapi_conn: Any, connection_record: Any) -> None:
        connection_record.info["karu_checkin_at"] = clock()

    @event.listens_for(sync_engine, "reset")
    def _on_reset(dbapi_conn: Any, _connection_record: Any, reset_state: Any) -> None:
        if not reset_state.asyncio_safe or reset_state.terminate_only:
            return
        # With pool_reset_on_return=None on PostgreSQL, only roll back when a transaction
        # is actually open (psycopg TransactionStatus.IDLE == 0); avoids a no-op async switch.
        driver = getattr(dbapi_conn, "driver_connection", None)
        info = getattr(driver, "info", None)
        if info is not None and info.transaction_status != 0:
            dbapi_conn.rollback()

    @event.listens_for(sync_engine, "checkout")
    def _on_checkout(dbapi_conn: Any, connection_record: Any, _connection_proxy: Any) -> None:
        last_checkin = connection_record.info.get("karu_checkin_at")
        if last_checkin is None or (clock() - last_checkin) < idle_seconds:
            return
        try:
            alive = dialect.do_ping(dbapi_conn)
        except Exception as exc:
            if dialect.is_disconnect(exc, dbapi_conn, None):
                raise InvalidatePoolError() from exc
            raise
        if not alive:
            raise InvalidatePoolError()


def create_async_db_engine(
    url: str,
    *,
    pool_size: int = 10,
    max_overflow: int = 20,
    password_provider: PasswordProvider | None = None,
) -> tuple[AsyncEngine, str]:
    """Create a configured async SQLAlchemy Core engine and normalized dialect name."""
    sa_url, dialect_name = normalize_db_url(url)

    if dialect_name == "sqlite":
        memory = is_sqlite_memory(sa_url)
        if memory:
            # One shared in-memory connection (each new connection would be a *different* empty
            # database), handed out to one checkout at a time: concurrent requests queue for the
            # connection instead of interleaving BEGINs on it ("cannot start a transaction
            # within a transaction"). Re-entrant checkouts from the task that already holds it
            # fail with a pool timeout after ``MEMORY_POOL_TIMEOUT`` seconds.
            engine = create_async_engine(
                sa_url,
                hide_parameters=True,
                poolclass=AsyncAdaptedQueuePool,
                pool_size=1,
                max_overflow=0,
                pool_timeout=MEMORY_POOL_TIMEOUT,
                pool_recycle=-1,
                connect_args={"check_same_thread": False, "factory": DecimalConnection},
            )
        else:
            ensure_sqlite_parent_dir(sa_url)
            engine = create_async_engine(
                sa_url,
                hide_parameters=True,
                connect_args={
                    "check_same_thread": False,
                    "timeout": 5.0,
                    "factory": DecimalConnection,
                },
            )
        configure_sqlite_events(engine, memory=memory)
    else:
        engine = create_async_engine(
            sa_url,
            hide_parameters=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_reset_on_return=None,
            connect_args={"async_creator_fn": _postgres_connector(password_provider)},
        )
        _configure_idle_pre_ping(engine)
        dialect: Any = engine.dialect
        dialect.ischema_names = {**dialect.ischema_names, "vector": VectorType}

    configure_session_events(engine)
    return engine, dialect_name


async def _pg_set_default_readonly(driver: Any, *, read_only: bool) -> None:
    sql = (
        "SET default_transaction_read_only = on"
        if read_only
        else "SET default_transaction_read_only = off"
    )
    was_autocommit = driver.autocommit
    if not was_autocommit:
        await driver.set_autocommit(True)
    try:
        await driver.execute(sql)
    finally:
        if not was_autocommit:
            await driver.set_autocommit(False)


async def _sync_readonly_mode(conn: AsyncConnection, dialect_name: str, *, read_only: bool) -> None:
    """Switch a pooled connection between read-only and read-write only when its mode changes."""
    if not hasattr(conn, "info") or not hasattr(conn, "engine"):
        return
    if dialect_name == "sqlite":
        if is_sqlite_memory(unquote(str(conn.engine.url))):
            return
        info = conn.info
        if bool(info.get("karu_query_only", False)) == read_only:
            return
        driver: Any = (await conn.get_raw_connection()).driver_connection
        await driver.execute("PRAGMA query_only = ON" if read_only else "PRAGMA query_only = OFF")
        info["karu_query_only"] = read_only
    elif dialect_name == "postgresql":
        info = conn.info
        if bool(info.get("karu_pg_readonly", False)) == read_only:
            return
        driver = (await conn.get_raw_connection()).driver_connection
        if driver is not None and hasattr(driver, "execute"):
            await _pg_set_default_readonly(driver, read_only=read_only)
            info["karu_pg_readonly"] = read_only


async def open_connection(
    engine: AsyncEngine,
    dialect_name: str,
    *,
    read_only: bool = False,
    autocommit: bool = False,
) -> AsyncConnection:
    """Check a connection out of the pool, raising connection failures as ``DBError``.

    The pool replaces its own stale connections; this retries a new one that is dropped once.
    """
    for attempt in range(2):
        conn: AsyncConnection | None = None
        try:
            conn = await engine.connect()
            if autocommit and dialect_name == "postgresql" and hasattr(conn, "execution_options"):
                conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await _sync_readonly_mode(conn, dialect_name, read_only=read_only)
            return conn
        except BaseException as exc:
            if conn is not None:
                with contextlib.suppress(Exception):
                    await conn.invalidate(exc)
                with contextlib.suppress(Exception):
                    await conn.close()
            if not _is_connect_exc(exc):
                raise
            if attempt == 0 and is_connection_lost(exc):
                continue
            raise translate_db_error(exc, dialect_name) from exc
    raise AssertionError("unreachable")  # pragma: no cover


async def open_cursor_stream(
    engine: AsyncEngine,
    dialect_name: str,
    stmt: Any,
    bound: dict[str, Any],
    *,
    retry_safe: bool = False,
) -> tuple[AsyncConnection, Any]:
    """Open a streaming cursor outside a transaction, retrying only when retry_safe=True."""
    for attempt in range(2 if retry_safe else 1):
        conn = await open_connection(engine, dialect_name)
        try:
            return conn, await conn.stream(stmt, bound)
        except BaseException as exc:
            lost = is_connection_lost(exc)
            if lost:
                with contextlib.suppress(Exception):
                    await conn.invalidate(exc)
            await conn.close()
            if attempt == 0 and retry_safe and lost:
                continue
            raise
    raise AssertionError("unreachable")  # pragma: no cover


async def _standalone_read_conn(
    conn: AsyncConnection, dialect_name: str, *, retry: bool
) -> AsyncConnection:
    """Skip implicit ``BEGIN``/``ROLLBACK`` for retry-safe standalone reads."""
    if not retry or not hasattr(conn, "execution_options"):
        return conn
    if dialect_name == "sqlite":
        return await skip_sqlite_begin(conn)
    if dialect_name == "postgresql":
        return await conn.execution_options(isolation_level="AUTOCOMMIT")
    return conn


async def execute_standalone[T](
    db: Any,
    engine: AsyncEngine,
    fn: Callable[[AsyncConnection], Awaitable[T]],
    *,
    sql_hint: Any,
    params_hint: Any,
    is_write: bool,
    is_replica: bool,
    retry: bool,
    undo_on_error: bool = False,
) -> T:
    """Execute fn on a standalone connection; ``retry`` runs it again after a lost connection."""
    max_attempts = 2 if retry else 1
    dialect_name = db.dialect.name
    has_listeners = bool(db._listeners)
    for attempt in range(max_attempts):
        start = time.perf_counter() if has_listeners else 0.0
        err: str | None = None
        conn: AsyncConnection | None = None
        try:
            conn = await engine.connect()
            if is_write:
                if (
                    dialect_name == "postgresql"
                    and not undo_on_error
                    and hasattr(conn, "execution_options")
                ):
                    try:
                        write_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
                        await _sync_readonly_mode(write_conn, dialect_name, read_only=False)
                    except BaseException as sync_exc:
                        with contextlib.suppress(Exception):
                            await conn.invalidate(sync_exc)
                        raise
                    return await fn(write_conn)
                try:
                    await _sync_readonly_mode(conn, dialect_name, read_only=False)
                except BaseException as sync_exc:
                    with contextlib.suppress(Exception):
                        await conn.invalidate(sync_exc)
                    raise
                async with (await begin_as_writer(conn)).begin():
                    return await fn(conn)
            read_conn = await _standalone_read_conn(conn, dialect_name, retry=retry)
            return await fn(read_conn)
        except BaseException as exc:
            err = str(exc) if has_listeners else None
            lost = is_connection_lost(exc)
            if conn is not None and lost:
                with contextlib.suppress(Exception):
                    await conn.invalidate(exc)
            if attempt + 1 < max_attempts and lost:
                continue
            if conn is None and _is_connect_exc(exc):
                raise translate_db_error(exc, dialect_name) from exc
            db._raise_mapped(exc)
        finally:
            if conn is not None:
                await conn.close()
            if has_listeners:
                db._emit(
                    sql_hint,
                    params_hint,
                    start,
                    is_write=is_write,
                    is_replica=is_replica,
                    error=err,
                )
    raise AssertionError("unreachable")  # pragma: no cover


def coerce_sql(
    sql: str | RawExpr, params: Mapping[str, Any] | None, dialect_name: str
) -> tuple[sa.TextClause, dict[str, Any]]:
    if isinstance(sql, RawExpr):
        sql, params = sql.sql, {**sql.params, **(params or {})}
    bound = {key: to_db_value(val) for key, val in (params or {}).items()}
    if dialect_name == "sqlite":
        bound = {k: to_sqlite_number(v) if isinstance(v, Decimal) else v for k, v in bound.items()}
    return sa.text(sql), bound


def is_db_exc(exc: BaseException) -> bool:
    return isinstance(exc, (SQLAlchemyError, ConnectionResetError, BrokenPipeError))


def _is_connect_exc(exc: BaseException) -> bool:
    return isinstance(exc, (SQLAlchemyError, OSError, TimeoutError))


async def stream_mappings(result: Any) -> AsyncIterator[dict[str, Any]]:
    try:
        async for row in result.mappings():
            yield dict(row)
    finally:
        await result.close()


@lru_cache(maxsize=256)
def _has_duplicate_keys(keys: tuple[str, ...]) -> bool:
    return len(set(keys)) < len(keys)


def rows_as_dicts(result: Any) -> list[dict[str, Any]]:
    keys = tuple(result.keys())
    columns = result.cursor.description
    if len(columns) != len(keys):  # SQLAlchemy cached them before "*" got more columns
        keys = tuple(column[0] for column in columns)
    # Refuses the names that two joined tables share.
    if len(keys) > 1 and _has_duplicate_keys(keys):
        return [dict(row) for row in result.mappings()]
    return [dict(zip(keys, row, strict=True)) for row in result.fetchall()]


async def fetch_all(
    conn: AsyncConnection, stmt: Any, bound: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    return rows_as_dicts(await conn.execute(stmt, bound))


async def fetch_scalar(
    conn: AsyncConnection, stmt: Any, bound: dict[str, Any] | None = None
) -> Any:
    return (await conn.execute(stmt, bound)).scalar_one_or_none()


async def exec_stmt(
    conn: AsyncConnection, stmt: Any, bound: dict[str, Any] | list[dict[str, Any]] | None = None
) -> ExecResult:
    """Run a write. A list of ``bound`` rows is sent in batches that fit the driver's limits."""
    res = await conn.execute(stmt, bound, execution_options={"preserve_rowcount": True})
    rows = tuple(rows_as_dicts(res)) if res.returns_rows else ()
    # With RETURNING, SQLAlchemy counts the rows sent, not those ON CONFLICT DO NOTHING kept.
    count = len(rows) if res.returns_rows else int(res.rowcount or 0)
    return ExecResult(count, getattr(res, "lastrowid", None), rows)
