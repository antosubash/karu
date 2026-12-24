"""ContextVar mappings for per-DB active transactions, pinned connections, and sticky routing."""

from __future__ import annotations

import contextlib
import contextvars
import inspect
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from karu._internal.scope import (
    DB_STICKY_ALL_KEY,
    DB_STICKY_PREFIX,
    bind_tx,
    current_tx,
    current_unit,
    is_tx_suppressed,
    reset_tx,
)

__all__ = [
    "bind_db_tx",
    "bind_pinned_conn",
    "bind_test_tx",
    "get_db_tx",
    "get_pinned_conn",
    "is_writer_forced",
    "mark_sticky",
    "pinned_statement",
    "reset_db_tx",
    "reset_pinned_conn",
    "reset_test_tx",
    "run_after_commit",
    "run_bound",
    "tx_statement",
    "writer",
]

_writer_override: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "karu_db_writer_override", default=frozenset()
)
_db_tx_map: contextvars.ContextVar[tuple[tuple[str, Any], ...]] = contextvars.ContextVar(
    "karu_db_tx_map", default=()
)
_test_tx_map: contextvars.ContextVar[tuple[tuple[str, Any], ...]] = contextvars.ContextVar(
    "karu_db_test_tx_map", default=()
)
_pinned_conns: contextvars.ContextVar[tuple[tuple[str, AsyncConnection], ...]] = (
    contextvars.ContextVar("karu_db_pinned_conns", default=())
)


def _map_get[T](entries: tuple[tuple[str, T], ...], key: str) -> T | None:
    for k, v in entries:
        if k == key:
            return v
    return None


def _map_set[T](
    entries: tuple[tuple[str, T], ...], key: str, value: T
) -> tuple[tuple[str, T], ...]:
    filtered = tuple((k, v) for k, v in entries if k != key)
    return (*filtered, (key, value))


def get_db_tx(db_identity: str) -> Any | None:
    """Return the active TransactionScope for db_identity, honoring without_transaction()."""
    if current_tx() is not None:
        found = _map_get(_db_tx_map.get(), db_identity)
        if found is not None:
            return found
    if is_tx_suppressed():
        return None
    return _map_get(_test_tx_map.get(), db_identity)


def bind_test_tx(db_identity: str, tx: Any) -> contextvars.Token[tuple[tuple[str, Any], ...]]:
    """Bind a RefreshDatabase transaction preserved across enter_unit() boundaries."""
    return _test_tx_map.set(_map_set(_test_tx_map.get(), db_identity, tx))


def reset_test_tx(token: contextvars.Token[tuple[tuple[str, Any], ...]]) -> None:
    """Restore the previous RefreshDatabase transaction map."""
    _test_tx_map.reset(token)


def bind_db_tx(db_identity: str, tx: Any) -> tuple[contextvars.Token[Any], contextvars.Token[Any]]:
    """Bind tx as both the global primary tx (for after_commit) and per-DB active tx."""
    primary_tok = bind_tx(tx)
    map_tok = _db_tx_map.set(_map_set(_db_tx_map.get(), db_identity, tx))
    return primary_tok, map_tok


def reset_db_tx(tokens: tuple[contextvars.Token[Any], contextvars.Token[Any]]) -> None:
    """Unconditionally restore both primary and per-DB transaction ContextVars."""
    primary_tok, map_tok = tokens
    try:
        _db_tx_map.reset(map_tok)
    finally:
        reset_tx(primary_tok)


def get_pinned_conn(db_identity: str) -> AsyncConnection | None:
    """Return a connection pinned for db_identity (e.g. without_foreign_key_constraints)."""
    return _map_get(_pinned_conns.get(), db_identity)


def bind_pinned_conn(
    db_identity: str, conn: AsyncConnection
) -> contextvars.Token[tuple[tuple[str, AsyncConnection], ...]]:
    """Pin conn for db_identity within the current async context."""
    return _pinned_conns.set(_map_set(_pinned_conns.get(), db_identity, conn))


def reset_pinned_conn(
    token: contextvars.Token[tuple[tuple[str, AsyncConnection], ...]],
) -> None:
    """Restore the previous pinned connection map."""
    _pinned_conns.reset(token)


def mark_sticky(db_identity: str) -> None:
    """Pin subsequent reads in the active UnitScope to the primary engine."""
    unit = current_unit()
    if unit is not None:
        unit.set_extra(f"{DB_STICKY_PREFIX}{db_identity}", True)


def is_writer_forced(db_identity: str) -> bool:
    """Return True if reads for db_identity must route to the primary engine."""
    override = _writer_override.get()
    if DB_STICKY_ALL_KEY in override or db_identity in override:
        return True
    unit = current_unit()
    if unit is None:
        return False
    return bool(
        unit.get_extra(f"{DB_STICKY_PREFIX}{DB_STICKY_ALL_KEY}", False)
        or unit.get_extra(f"{DB_STICKY_PREFIX}{db_identity}", False)
    )


@contextlib.contextmanager
def writer(db: Any = None) -> Generator[None]:
    """Force reads inside this block to route to the primary (writer) engine."""
    current = _writer_override.get()
    key = DB_STICKY_ALL_KEY if db is None else str(db.identity)
    token = _writer_override.set(current | {key})
    try:
        yield
    finally:
        _writer_override.reset(token)


async def run_after_commit(callbacks: Sequence[Callable[[], Awaitable[Any] | Any]]) -> None:
    """Run every callback, then raise what failed: the data is committed either way."""
    errors: list[Exception] = []
    for fn in callbacks:
        try:
            result = fn()
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            errors.append(exc)
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise ExceptionGroup("Several after-commit callbacks failed", errors)


@contextlib.asynccontextmanager
async def tx_statement(tx: Any) -> AsyncGenerator[AsyncConnection]:
    """Yield an active transaction's connection for one statement, guarded against overlap."""
    async with tx.operation_guard():
        if tx.statement_savepoints and tx.db.dialect.name == "postgresql":
            async with tx.conn.begin_nested():
                yield tx.conn
        else:
            yield tx.conn


@contextlib.asynccontextmanager
async def pinned_statement(conn: AsyncConnection) -> AsyncGenerator[AsyncConnection]:
    """Yield a pinned connection for one statement, committed on its own."""
    async with conn.begin():
        yield conn


async def run_bound[T](
    statement: contextlib.AbstractAsyncContextManager[AsyncConnection],
    fn: Callable[[AsyncConnection], Awaitable[T]],
    *,
    sql_hint: str,
    params_hint: Any,
    is_write: bool,
    emit: Callable[..., None],
    raise_mapped: Callable[..., None],
) -> T:
    """Execute fn on a connection that is already bound to the current context."""
    start, err = time.perf_counter(), None
    try:
        async with statement as conn:
            return await fn(conn)
    except BaseException as exc:
        err = str(exc)
        raise_mapped(exc, only_db=True)
    finally:
        emit(sql_hint, params_hint, start, is_write=is_write, is_replica=False, error=err)
    raise AssertionError("unreachable")  # pragma: no cover
