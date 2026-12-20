"""Async SQLAlchemy Core database layer, query builder, transactions, and replicas."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Generator, Mapping, Sequence
from typing import Any

from karu._internal.errors import ScopeError
from karu._internal.scope import get_attr_without_masking, require_app
from karu.config.models import DatabaseConfig
from karu.db.connection import DB
from karu.db.dialect import (
    Dialect,
    PostgresDialect,
    SQLiteDialect,
    get_dialect,
    normalize_db_url,
    validate_identifier,
)
from karu.db.engine import PasswordProvider, create_async_db_engine, is_sqlite_memory
from karu.db.errors import (
    ConnectionLostError,
    DBError,
    DialectCapabilityError,
    ForeignKeyViolationError,
    InvalidIdentifierError,
    MultipleRowsError,
    NotFoundError,
    NotNullViolationError,
    TransactionConcurrencyError,
    UniqueViolationError,
    is_connection_lost,
    translate_db_error,
)
from karu.db.query import Query
from karu.db.registry import TableRegistry
from karu.db.tx import TransactionScope
from karu.db.tx import in_transaction as _in_tx
from karu.db.tx import observe_transaction as _observe_tx
from karu.db.tx import writer as _writer
from karu.db.types import (
    JSON,
    BaseTransactionObserver,
    ExecResult,
    QueryEvent,
    QueryListener,
    RawExpr,
    TransactionObserver,
    Vector,
    raw,
    values,
)

__all__ = [
    "DB",
    "JSON",
    "BaseTransactionObserver",
    "ConnectionLostError",
    "DBError",
    "Dialect",
    "DialectCapabilityError",
    "ExecResult",
    "ForeignKeyViolationError",
    "InvalidIdentifierError",
    "MultipleRowsError",
    "NotFoundError",
    "NotNullViolationError",
    "PasswordProvider",
    "PostgresDialect",
    "Query",
    "QueryEvent",
    "QueryListener",
    "RawExpr",
    "SQLiteDialect",
    "TableRegistry",
    "TransactionConcurrencyError",
    "TransactionObserver",
    "TransactionScope",
    "UniqueViolationError",
    "Vector",
    "create_async_db_engine",
    "current",
    "cursor",
    "exec",
    "get_dialect",
    "in_transaction",
    "is_connection_lost",
    "is_sqlite_memory",
    "normalize_db_url",
    "observe_transaction",
    "open_db",
    "raw",
    "scalar",
    "select",
    "select_first",
    "select_one",
    "table",
    "transaction",
    "translate_db_error",
    "validate_identifier",
    "values",
    "writer",
]


def open_db(
    cfg: DatabaseConfig,
    *,
    password_provider: PasswordProvider | None = None,
    query_listeners: Sequence[QueryListener] = (),
    observers: Sequence[TransactionObserver] = (),
) -> DB:
    """Create a DB instance configured from a DatabaseConfig dataclass."""
    primary_engine, dialect_name = create_async_db_engine(
        cfg.url.get_secret_value(),
        pool_size=cfg.pool_size,
        max_overflow=cfg.max_overflow,
        idle_ping_seconds=cfg.idle_ping_seconds,
        password_provider=password_provider,
    )
    read_engines = []
    for read_url in cfg.read_urls:
        raw_read = read_url.get_secret_value().strip()
        if not raw_read:
            continue
        r_engine, r_dialect = create_async_db_engine(
            raw_read,
            pool_size=cfg.pool_size,
            max_overflow=cfg.max_overflow,
            idle_ping_seconds=cfg.idle_ping_seconds,
            password_provider=password_provider,
        )
        if r_dialect != dialect_name:
            raise DialectCapabilityError(
                f"Read replica dialect {r_dialect!r} does not match primary {dialect_name!r}."
            )
        read_engines.append(r_engine)
    return DB(
        primary_engine,
        get_dialect(dialect_name),
        read_engines=read_engines,
        sticky=cfg.sticky,
        listeners=query_listeners,
        observers=observers,
    )


def current(caller: str = "karu.db.current", *, hint: str | None = None) -> DB:
    """Return the DB instance attached to the active UnitScope's App.

    ``caller`` names the helper in the error message; ``hint`` is the call-site alternative to a
    scope (default: use ``app.db`` directly).
    """
    app = require_app(caller, hint=hint or "use `app.db` directly")
    db: DB | None = get_attr_without_masking(app, "db")
    if db is None:
        raise ScopeError(
            "No database is attached to the active App. Configure one (DB_URL / "
            "Options.db) or pass an explicit `db=` argument to the model/query helper."
        )
    return db


def table(name: str) -> Query:
    return current().table(name)


@contextlib.asynccontextmanager
async def transaction() -> AsyncGenerator[TransactionScope]:
    async with current().transaction() as tx:
        yield tx


def in_transaction(db: DB | None = None) -> bool:
    return _in_tx(db)


def observe_transaction(observer: TransactionObserver, db: DB | None = None) -> None:
    _observe_tx(observer, db)


@contextlib.contextmanager
def writer(db: DB | None = None) -> Generator[None]:
    with _writer(db):
        yield


async def select(
    sql: str | RawExpr,
    params: Mapping[str, Any] | None = None,
    *,
    force_writer: bool = False,
    retry_safe: bool = False,
) -> list[dict[str, Any]]:
    return await current().select(sql, params, force_writer=force_writer, retry_safe=retry_safe)


async def select_one(
    sql: str | RawExpr,
    params: Mapping[str, Any] | None = None,
    *,
    force_writer: bool = False,
    retry_safe: bool = False,
) -> dict[str, Any]:
    return await current().select_one(sql, params, force_writer=force_writer, retry_safe=retry_safe)


async def select_first(
    sql: str | RawExpr,
    params: Mapping[str, Any] | None = None,
    *,
    force_writer: bool = False,
    retry_safe: bool = False,
) -> dict[str, Any] | None:
    return await current().select_first(
        sql, params, force_writer=force_writer, retry_safe=retry_safe
    )


async def scalar(
    sql: str | RawExpr,
    params: Mapping[str, Any] | None = None,
    *,
    force_writer: bool = False,
    retry_safe: bool = False,
) -> Any:
    return await current().scalar(sql, params, force_writer=force_writer, retry_safe=retry_safe)


async def exec(
    sql: str | RawExpr,
    params: Mapping[str, Any] | None = None,
    *,
    idempotent: bool = False,
) -> ExecResult:
    return await current().exec(sql, params, idempotent=idempotent)


@contextlib.asynccontextmanager
async def cursor(
    sql: str | RawExpr | Any,
    params: Mapping[str, Any] | None = None,
    *,
    force_writer: bool = False,
    retry_safe: bool = False,
) -> AsyncGenerator[AsyncIterator[dict[str, Any]]]:
    async with current().cursor(
        sql, params, force_writer=force_writer, retry_safe=retry_safe
    ) as it:
        yield it
