"""Transaction scope, savepoint callback stack, concurrency guard, and sticky routing."""

from __future__ import annotations

import contextlib
import contextvars
import inspect
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from karu._internal.scope import current_tx, current_unit
from karu.db.errors import TransactionConcurrencyError
from karu.db.types import TransactionObserver

__all__ = [
    "TransactionScope",
    "in_transaction",
    "is_writer_forced",
    "mark_sticky",
    "observe_transaction",
    "open_root_tx",
    "open_savepoint",
    "run_after_commit",
    "run_in_tx",
    "writer",
]

type AfterCommitFn = Callable[[], Awaitable[Any] | Any]

_STICKY_PREFIX = "karu_db_sticky:"
_ALL_WRITERS_KEY = "*"

_writer_override: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "karu_db_writer_override", default=frozenset()
)


class TransactionScope:
    """Tracks one active connection's transaction/savepoint stack and hooks."""

    __slots__ = (
        "_after_commit_stack",
        "_in_use",
        "_observers",
        "as_committed",
        "conn",
        "db",
        "depth",
    )

    def __init__(
        self,
        db: Any,
        conn: AsyncConnection,
        observers: tuple[TransactionObserver, ...] = (),
    ) -> None:
        self.db = db
        self.conn = conn
        self.depth: int = 1
        self._in_use: bool = False
        self._after_commit_stack: list[list[AfterCommitFn]] = [[]]
        self._observers: list[TransactionObserver] = list(observers)
        self.as_committed: bool = False

    @contextlib.contextmanager
    def acquire_guard(self) -> Generator[None]:
        """Prevent two concurrent tasks from sharing the same transaction connection."""
        if self._in_use:
            raise TransactionConcurrencyError(
                "Concurrent database operations on the same active transaction are not allowed."
            )
        self._in_use = True
        try:
            yield
        finally:
            self._in_use = False

    def push_level(self) -> None:
        self.depth += 1
        self._after_commit_stack.append([])

    def pop_commit(self) -> list[AfterCommitFn]:
        """Pop the current level on commit.

        Returns drained callbacks when exiting the outermost level; otherwise
        merges inner callbacks into the parent level.
        """
        level_callbacks = self._after_commit_stack.pop()
        self.depth -= 1
        if self.depth == 0:
            self.as_committed = True
            return level_callbacks
        self._after_commit_stack[-1].extend(level_callbacks)
        return []

    def pop_rollback(self) -> None:
        """Discard callbacks registered inside the rolled-back level."""
        self._after_commit_stack.pop()
        self.depth -= 1

    def after_commit(self, fn: AfterCommitFn) -> None:
        """Defer fn until the outermost transaction commits."""
        if not self._after_commit_stack:
            raise RuntimeError("Cannot register after_commit callback on a closed transaction.")
        self._after_commit_stack[-1].append(fn)

    def add_observer(self, observer: TransactionObserver) -> None:
        self._observers.append(observer)

    async def notify_savepoint(self) -> None:
        for obs in tuple(self._observers):
            res = obs.on_savepoint()
            if inspect.isawaitable(res):
                await res

    async def notify_release(self) -> None:
        for obs in tuple(self._observers):
            res = obs.on_release()
            if inspect.isawaitable(res):
                await res

    async def notify_commit(self) -> None:
        for obs in tuple(self._observers):
            res = obs.on_commit()
            if inspect.isawaitable(res):
                await res

    async def notify_rollback(self) -> None:
        for obs in tuple(self._observers):
            res = obs.on_rollback()
            if inspect.isawaitable(res):
                await res


def mark_sticky(db_identity: str) -> None:
    """Pin subsequent reads in the active UnitScope to the primary engine."""
    unit = current_unit()
    if unit is not None:
        unit.set_extra(f"{_STICKY_PREFIX}{db_identity}", True)


def is_writer_forced(db_identity: str) -> bool:
    """Return True if reads for db_identity must route to the primary engine."""
    override = _writer_override.get()
    if _ALL_WRITERS_KEY in override or db_identity in override:
        return True
    unit = current_unit()
    return bool(unit is not None and unit.get_extra(f"{_STICKY_PREFIX}{db_identity}", False))


def in_transaction(db: Any = None) -> bool:
    """Return True if a transaction is currently active (optionally scoped to db)."""
    tx = current_tx()
    if not isinstance(tx, TransactionScope):
        return False
    if db is not None:
        return tx.db is db
    return True


def observe_transaction(observer: TransactionObserver, db: Any = None) -> None:
    """Attach observer to the active transaction (optionally verifying it belongs to db)."""
    tx = current_tx()
    if not isinstance(tx, TransactionScope):
        raise RuntimeError("observe_transaction() requires an active transaction.")
    if db is not None and tx.db is not db:
        raise RuntimeError("Active transaction belongs to a different DB instance.")
    tx.add_observer(observer)


@contextlib.contextmanager
def writer(db: Any = None) -> Generator[None]:
    """Force reads inside this block to route to the primary (writer) engine."""
    current = _writer_override.get()
    key = _ALL_WRITERS_KEY if db is None else str(db.identity)
    token = _writer_override.set(current | {key})
    try:
        yield
    finally:
        _writer_override.reset(token)


async def run_after_commit(callbacks: Sequence[AfterCommitFn]) -> None:
    for fn in callbacks:
        result = fn()
        if inspect.isawaitable(result):
            await result


@contextlib.asynccontextmanager
async def open_savepoint(
    existing: TransactionScope,
    raise_mapped: Callable[..., None],
) -> AsyncGenerator[TransactionScope]:
    """Open a nested SAVEPOINT on an active TransactionScope."""
    with existing.acquire_guard():
        savepoint = await existing.conn.begin_nested()
    existing.push_level()
    try:
        await existing.notify_savepoint()
        yield existing
    except BaseException as exc:
        await savepoint.rollback()
        existing.pop_rollback()
        await existing.notify_rollback()
        raise_mapped(exc, only_db=True)
    else:
        await savepoint.commit()
        existing.pop_commit()
        await existing.notify_release()


async def run_in_tx[T](
    tx: TransactionScope,
    fn: Callable[[AsyncConnection], Awaitable[T]],
    *,
    sql_hint: str,
    params_hint: Any,
    is_write: bool,
    emit: Callable[..., None],
    raise_mapped: Callable[[BaseException], None],
) -> T:
    """Execute fn on an active transaction connection with concurrency guard."""
    start, err = time.perf_counter(), None
    try:
        with tx.acquire_guard():
            return await fn(tx.conn)
    except BaseException as exc:
        err = str(exc)
        raise_mapped(exc)
    finally:
        emit(sql_hint, params_hint, start, is_write=is_write, is_replica=False, error=err)
    raise AssertionError("unreachable")  # pragma: no cover


@contextlib.asynccontextmanager
async def open_root_tx(
    db: Any,
    conn: AsyncConnection,
    observers: tuple[TransactionObserver, ...],
    bind_fn: Callable[[TransactionScope], Any],
    reset_fn: Callable[[Any], None],
    raise_mapped: Callable[..., None],
    translate_fn: Callable[[BaseException, str], BaseException],
) -> AsyncGenerator[TransactionScope]:
    """Open the outermost transaction, draining after_commit callbacks after reset."""
    try:
        sa_tx = await conn.begin()
    except BaseException as exc:
        await conn.close()
        raise translate_fn(exc, db.dialect.name) from exc
    tx = TransactionScope(db, conn, observers)
    token = bind_fn(tx)
    callbacks: list[AfterCommitFn] = []
    try:
        yield tx
        await sa_tx.commit()
        callbacks = tx.pop_commit()
    except BaseException as exc:
        if sa_tx.is_active:
            await sa_tx.rollback()
        tx.pop_rollback()
        reset_fn(token)
        await tx.notify_rollback()
        raise_mapped(exc, only_db=True)
    else:
        reset_fn(token)
        await tx.notify_commit()
        await run_after_commit(callbacks)
    finally:
        await conn.close()
