"""Async SQLAlchemy Core engine factory with SQLite WAL, IAM auth, and idle ping."""

from __future__ import annotations

import contextlib
import inspect
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool

from karu.db._sqlite import (
    MEMORY_POOL_TIMEOUT,
    begin_as_writer,
    configure_sqlite_events,
    is_sqlite_memory,
)
from karu.db.dialect import VectorType, ensure_sqlite_parent_dir, normalize_db_url
from karu.db.errors import ConnectionLostError, is_connection_lost, translate_db_error
from karu.db.types import ExecResult, RawExpr, to_db_value, to_sqlite_number

__all__ = [
    "PasswordProvider",
    "coerce_sql",
    "connect_with_retry",
    "create_async_db_engine",
    "ensure_fresh_connection",
    "exec_stmt",
    "execute_standalone",
    "fetch_all",
    "fetch_scalar",
    "is_db_exc",
    "is_sqlite_memory",
    "open_cursor_stream",
    "rows_as_dicts",
    "stream_mappings",
]

type PasswordProvider = Callable[[], Awaitable[str] | str]

_LAST_CHECKIN_KEY = "karu_last_checkin"
_NEEDS_PING_KEY = "karu_needs_ping"


def _configure_idle_ping_events(engine: AsyncEngine, *, idle_ping_seconds: float) -> None:
    threshold = max(0.0, float(idle_ping_seconds))

    @event.listens_for(engine.sync_engine, "checkin")
    def _on_checkin(_dbapi_conn: Any, connection_record: Any) -> None:
        if connection_record is not None:
            connection_record.info[_LAST_CHECKIN_KEY] = time.monotonic()

    @event.listens_for(engine.sync_engine, "checkout")
    def _on_checkout(_dbapi_conn: Any, connection_record: Any, _proxy: Any) -> None:
        if connection_record is None:
            return
        last = connection_record.info.get(_LAST_CHECKIN_KEY)
        if last is not None and (time.monotonic() - last) > threshold:
            connection_record.info[_NEEDS_PING_KEY] = True


def _build_psycopg_async_creator(
    sa_url: str,
    password_provider: PasswordProvider,
) -> Callable[[], Awaitable[Any]]:
    parsed = sa.make_url(sa_url)
    base_kwargs: dict[str, Any] = {
        k: v
        for k, v in (
            ("host", parsed.host),
            ("port", parsed.port),
            ("user", parsed.username),
            ("dbname", parsed.database),
        )
        if v is not None
    }
    for key, val in parsed.query.items():
        base_kwargs[key] = val[0] if isinstance(val, tuple) else val

    async def _async_creator() -> Any:
        import psycopg

        pw = password_provider()
        if inspect.isawaitable(pw):
            pw = await pw
        return await psycopg.AsyncConnection.connect(**base_kwargs, password=pw)

    return _async_creator


def create_async_db_engine(
    url: str,
    *,
    pool_size: int = 5,
    max_overflow: int = 10,
    idle_ping_seconds: float = 1.0,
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
                poolclass=AsyncAdaptedQueuePool,
                pool_size=1,
                max_overflow=0,
                pool_timeout=MEMORY_POOL_TIMEOUT,
                pool_recycle=-1,
                pool_pre_ping=False,
                connect_args={"check_same_thread": False},
            )
        else:
            ensure_sqlite_parent_dir(sa_url)
            engine = create_async_engine(
                sa_url,
                pool_pre_ping=False,
                connect_args={"check_same_thread": False, "timeout": 5.0},
            )
        configure_sqlite_events(engine, memory=memory)
    else:
        kwargs: dict[str, Any] = {
            "pool_pre_ping": False,
            "pool_size": pool_size,
            "max_overflow": max_overflow,
        }
        if password_provider is not None:
            kwargs["async_creator"] = _build_psycopg_async_creator(sa_url, password_provider)
        engine = create_async_engine(sa_url, **kwargs)
        dialect: Any = engine.dialect
        dialect.ischema_names = {**dialect.ischema_names, "vector": VectorType}

    _configure_idle_ping_events(engine, idle_ping_seconds=idle_ping_seconds)
    return engine, dialect_name


async def ensure_fresh_connection(conn: AsyncConnection, dialect_name: str) -> None:
    """Ping a checked-out connection if it has been idle longer than idle_ping_seconds."""
    raw_conn = await conn.get_raw_connection()
    info: dict[str, Any] | None = getattr(raw_conn, "info", None)
    if not info or not info.pop(_NEEDS_PING_KEY, False):
        return
    try:
        await conn.execute(sa.text("SELECT 1"))
        if conn.in_transaction():
            await conn.rollback()
    except Exception as exc:
        await conn.invalidate(exc)
        translated = translate_db_error(exc, dialect_name)
        if isinstance(translated, ConnectionLostError):
            raise translated from exc
        raise ConnectionLostError(f"Idle connection health check failed: {exc}") from exc


async def connect_with_retry(engine: AsyncEngine, dialect_name: str) -> AsyncConnection:
    """Connect and run idle health check, retrying once on lost connection."""
    for attempt in range(2):
        conn: AsyncConnection | None = None
        try:
            conn = await engine.connect()
            await ensure_fresh_connection(conn, dialect_name)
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
        conn = await connect_with_retry(engine, dialect_name)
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
) -> T:
    """Execute fn on a standalone connection; ``retry`` runs it again after a lost connection."""
    max_attempts = 2 if retry else 1
    for attempt in range(max_attempts):
        start, err, conn, connected = time.perf_counter(), None, None, False
        try:
            conn = await engine.connect()
            await ensure_fresh_connection(conn, db.dialect.name)
            connected = True
            if is_write:
                async with (await begin_as_writer(conn)).begin():
                    return await fn(conn)
            return await fn(conn)
        except BaseException as exc:
            err = str(exc)
            lost = is_connection_lost(exc)
            if conn is not None and lost:
                with contextlib.suppress(Exception):
                    await conn.invalidate(exc)
            if attempt + 1 < max_attempts and lost:
                continue
            if not connected and _is_connect_exc(exc):
                raise translate_db_error(exc, db.dialect.name) from exc
            db._raise_mapped(exc)
        finally:
            if conn is not None:
                await conn.close()
            db._emit(
                sql_hint, params_hint, start, is_write=is_write, is_replica=is_replica, error=err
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


def rows_as_dicts(result: Any) -> list[dict[str, Any]]:
    keys = tuple(result.keys())
    columns = result.cursor.description
    if len(columns) != len(keys):  # SQLAlchemy cached them before "*" got more columns
        keys = tuple(column[0] for column in columns)
    if len(set(keys)) < len(keys):  # refuses the names that two joined tables share
        return [dict(row) for row in result.mappings()]
    return [dict(zip(keys, row, strict=True)) for row in result]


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
