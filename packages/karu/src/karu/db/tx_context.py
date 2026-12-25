"""ContextVar mappings for per-DB active transactions and sticky routing."""

from __future__ import annotations

import contextlib
import contextvars
import inspect
import time
from collections.abc import Awaitable, Callable, Generator, Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from karu._internal.scope import (
    DB_STICKY_ALL_EXTRA,
    DB_STICKY_ALL_KEY,
    DB_STICKY_PREFIX,
    after_commit_callbacks,
    bind_tx,
    current_tx,
    current_unit,
    is_tx_suppressed,
    merge_cow_attrs,
    reading_from_primary,
    reads_from_primary,
    reset_tx,
)

__all__ = [
    "bind_db_tx",
    "bind_test_tx",
    "get_db_tx",
    "is_writer_forced",
    "mark_sticky",
    "needs_statement_savepoint",
    "reset_db_tx",
    "reset_test_tx",
    "run_after_commit",
    "run_in_tx",
    "statement_in_tx",
    "without_sticky",
    "writer",
]

_sticky_paused: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "karu_db_sticky_paused", default=False
)
_db_tx_map: contextvars.ContextVar[tuple[tuple[str, Any], ...]] = contextvars.ContextVar(
    "karu_db_tx_map", default=()
)
_test_tx_map: contextvars.ContextVar[tuple[tuple[str, Any], ...]] = contextvars.ContextVar(
    "karu_db_test_tx_map", default=()
)


def _map_get[T](entries: tuple[tuple[str, T], ...], key: str) -> T | None:
    for k, v in entries:
        if k == key:
            return v
    return None


def get_db_tx(db_identity: str) -> Any | None:
    """Return the active TransactionScope for db_identity, honoring without_transaction()."""
    if current_tx() is not None:
        found = _map_get(_db_tx_map.get(), db_identity)
        if found is not None:
            return found
    if is_tx_suppressed():
        return None
    test_tx = _map_get(_test_tx_map.get(), db_identity)
    if test_tx is not None and getattr(test_tx, "closed", False) and not test_tx._has_turn():
        return None
    return test_tx


def bind_test_tx(db_identity: str, tx: Any) -> contextvars.Token[tuple[tuple[str, Any], ...]]:
    """Bind a RefreshDatabase transaction preserved across enter_unit() boundaries."""
    return _test_tx_map.set(merge_cow_attrs(_test_tx_map.get(), {db_identity: tx}))


def reset_test_tx(token: contextvars.Token[tuple[tuple[str, Any], ...]]) -> None:
    """Restore the previous RefreshDatabase transaction map."""
    _test_tx_map.reset(token)


def bind_db_tx(db_identity: str, tx: Any) -> tuple[contextvars.Token[Any], contextvars.Token[Any]]:
    """Bind tx as both the global primary tx (for after_commit) and per-DB active tx."""
    primary_tok = bind_tx(tx)
    map_tok = _db_tx_map.set(merge_cow_attrs(_db_tx_map.get(), {db_identity: tx}))
    return primary_tok, map_tok


def reset_db_tx(tokens: tuple[contextvars.Token[Any], contextvars.Token[Any]]) -> None:
    """Unconditionally restore both primary and per-DB transaction ContextVars."""
    primary_tok, map_tok = tokens
    try:
        _db_tx_map.reset(map_tok)
    finally:
        reset_tx(primary_tok)


@contextlib.contextmanager
def without_sticky() -> Generator[None]:
    """Don't pin later reads to the primary for writes made here, such as saving a session."""
    token = _sticky_paused.set(True)
    try:
        yield
    finally:
        _sticky_paused.reset(token)


def mark_sticky(db_identity: str) -> None:
    """Pin subsequent reads in the active UnitScope to the primary engine."""
    unit = current_unit()
    if unit is not None and not _sticky_paused.get():
        unit.set_extra(f"{DB_STICKY_PREFIX}{db_identity}", True)


def is_writer_forced(db_identity: str) -> bool:
    """Return True if reads for db_identity must route to the primary engine."""
    if reads_from_primary(db_identity):
        return True
    unit = current_unit()
    if unit is None:
        return False
    return bool(
        unit.get_extra(DB_STICKY_ALL_EXTRA, False)
        or unit.get_extra(f"{DB_STICKY_PREFIX}{db_identity}", False)
    )


@contextlib.contextmanager
def writer(db: Any = None) -> Generator[None]:
    """Force reads inside this block to route to the primary (writer) engine."""
    with reading_from_primary(DB_STICKY_ALL_KEY if db is None else str(db.identity)):
        yield


async def run_after_commit(callbacks: Sequence[Callable[[], Awaitable[Any] | Any]]) -> None:
    """Run every callback, then raise what failed: the data is committed either way."""
    errors: list[Exception] = []
    with after_commit_callbacks():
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


def needs_statement_savepoint(tx: Any) -> bool:
    """Return True if each statement gets a savepoint, so that a test survives a failed one."""
    return tx.statement_savepoints and tx.db.dialect.name == "postgresql"


@contextlib.contextmanager
def statement_in_tx(tx: Any, *, sql_hint: Any, params_hint: Any, is_write: bool) -> Generator[None]:
    """Guard one statement of a transaction, map its error and tell the query listeners."""
    start, err = time.perf_counter(), None
    try:
        with tx.operation_guard():
            yield
    except BaseException as exc:
        err = str(exc)
        tx.db._raise_mapped(exc)
    finally:
        tx.db._emit(
            sql_hint, params_hint, start, is_write=is_write, is_replica=tx.is_replica, error=err
        )


async def run_in_tx[T](
    tx: Any,
    fn: Callable[[AsyncConnection], Awaitable[T]],
    *,
    sql_hint: Any,
    params_hint: Any,
    is_write: bool,
    undo_on_error: bool,
) -> T:
    """Execute fn on an active transaction connection with ownership and concurrency guards.

    ``undo_on_error`` puts it in a savepoint, for a caller that catches the error and commits.
    """
    async with tx.turn():
        with statement_in_tx(tx, sql_hint=sql_hint, params_hint=params_hint, is_write=is_write):
            if not (undo_on_error or needs_statement_savepoint(tx)):
                return await fn(tx.conn)
            async with tx.conn.begin_nested():
                return await fn(tx.conn)
