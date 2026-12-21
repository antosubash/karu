"""Transaction scope, savepoint callback stack, task ownership, and concurrency guard."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from karu._internal.scope import current_tx
from karu.db.errors import TransactionConcurrencyError
from karu.db.tx_context import (
    bind_db_tx,
    bind_pinned_conn,
    get_db_tx,
    get_pinned_conn,
    is_writer_forced,
    mark_sticky,
    reset_db_tx,
    reset_pinned_conn,
    run_after_commit,
    run_in_tx,
    run_pinned,
    writer,
)
from karu.db.types import TransactionObserver

__all__ = [
    "TransactionScope",
    "bind_db_tx",
    "bind_pinned_conn",
    "get_db_tx",
    "get_pinned_conn",
    "in_transaction",
    "is_writer_forced",
    "mark_sticky",
    "observe_transaction",
    "open_root_tx",
    "open_savepoint",
    "reset_db_tx",
    "reset_pinned_conn",
    "run_after_commit",
    "run_in_tx",
    "run_pinned",
    "writer",
]

type AfterCommitFn = Callable[[], Awaitable[Any] | Any]


def _current_task() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


class TransactionScope:
    """Tracks one active connection's transaction/savepoint stack, ownership, and hooks."""

    __slots__ = (
        "_after_commit_stack",
        "_holder",
        "_in_use",
        "_lock",
        "_observers",
        "_owner_task",
        "as_committed",
        "conn",
        "db",
        "depth",
        "statement_savepoints",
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
        self._lock: asyncio.Lock | None = None
        self._holder: asyncio.Task[Any] | None = None
        self._owner_task: asyncio.Task[Any] | None = None
        self._after_commit_stack: list[list[AfterCommitFn]] = [[]]
        self._observers: list[TransactionObserver] = list(observers)
        self.as_committed: bool = False
        self.statement_savepoints: bool = False

    def check_owner(self) -> None:
        """Ensure only the owning asyncio.Task uses a savepoint-scoped transaction."""
        if self._owner_task is not None and self._owner_task is not _current_task():
            raise TransactionConcurrencyError(
                "Transaction or savepoint is owned by a different task."
            )

    @contextlib.contextmanager
    def acquire_guard(self) -> Generator[None]:
        """Prevent concurrent tasks or overlapping calls from sharing one transaction connection."""
        self.check_owner()
        if self._in_use:
            raise TransactionConcurrencyError(
                "Concurrent database operations on the same active transaction are not allowed."
            )
        self._in_use = True
        try:
            yield
        finally:
            self._in_use = False

    @contextlib.asynccontextmanager
    async def operation_guard(self) -> AsyncGenerator[None]:
        """Guard one statement; serialize concurrent units when sharing the test transaction.

        Under ``RefreshDatabase`` every request in a test shares one wrapping transaction, so
        interleaved units wait their turn on a lock. Outside it, concurrent use is app misuse
        and still raises ``TransactionConcurrencyError``.
        """
        if not self.as_committed:
            with self.acquire_guard():
                yield
            return
        self.check_owner()
        holder = self._holder
        if holder is not None and holder is _current_task():
            raise TransactionConcurrencyError(
                "Concurrent database operations on the same active transaction are not allowed."
            )
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            self._holder = _current_task()
            try:
                with self.acquire_guard():
                    yield
            finally:
                self._holder = None

    def push_level(self) -> None:
        self.check_owner()
        self.depth += 1
        self._after_commit_stack.append([])

    def pop_commit(self) -> list[AfterCommitFn]:
        """Pop the current level on commit, merging inner callbacks up or draining at root."""
        self.check_owner()
        level_callbacks = self._after_commit_stack.pop()
        self.depth -= 1
        if self.depth == 0:
            self.as_committed = True
            return level_callbacks
        if self.as_committed and self.depth == 1:
            return level_callbacks
        self._after_commit_stack[-1].extend(level_callbacks)
        return []

    def pop_rollback(self) -> None:
        """Discard callbacks registered inside the rolled-back level."""
        self.check_owner()
        if self._after_commit_stack:
            self._after_commit_stack.pop()
            self.depth = max(0, self.depth - 1)

    def after_commit(self, fn: AfterCommitFn) -> Awaitable[Any] | Any | None:
        """Defer fn until the outermost application transaction commits.

        When the only open transaction is the test-wrapping ``RefreshDatabase`` transaction
        (``as_committed`` and depth 1) the callback runs immediately, as it would in production
        with no open transaction; its result is returned so async callers can await it.
        """
        self.check_owner()
        if not self._after_commit_stack:
            raise RuntimeError("Cannot register after_commit callback on a closed transaction.")
        if self.as_committed and self.depth == 1:
            return fn()
        self._after_commit_stack[-1].append(fn)
        return None

    def add_observer(self, observer: TransactionObserver) -> None:
        self.check_owner()
        self._observers.append(observer)

    async def _notify(self, hook: str) -> None:
        for obs in tuple(self._observers):
            res = getattr(obs, hook)()
            if inspect.isawaitable(res):
                await res

    async def notify_savepoint(self) -> None:
        await self._notify("on_savepoint")

    async def notify_release(self) -> None:
        await self._notify("on_release")

    async def notify_commit(self) -> None:
        await self._notify("on_commit")

    async def notify_rollback(self) -> None:
        await self._notify("on_rollback")


def in_transaction(db: Any = None) -> bool:
    """Return True if a transaction is currently active (optionally scoped to db)."""
    if db is not None:
        return isinstance(get_db_tx(db.identity), TransactionScope)
    return isinstance(current_tx(), TransactionScope)


def observe_transaction(observer: TransactionObserver, db: Any = None) -> None:
    """Attach observer to the active transaction (optionally verifying it belongs to db)."""
    tx = get_db_tx(db.identity) if db is not None else current_tx()
    if not isinstance(tx, TransactionScope):
        raise RuntimeError("observe_transaction() requires an active transaction.")
    if db is not None and tx.db is not db:
        raise RuntimeError("Active transaction belongs to a different DB instance.")
    tx.add_observer(observer)


@contextlib.asynccontextmanager
async def open_savepoint(
    existing: TransactionScope,
    raise_mapped: Callable[..., None],
) -> AsyncGenerator[TransactionScope]:
    """Open a task-owned nested SAVEPOINT on an active TransactionScope."""
    existing.check_owner()
    prev_owner = existing._owner_task
    task = _current_task()
    with existing.acquire_guard():
        savepoint = await existing.conn.begin_nested()
    existing._owner_task = task
    existing.push_level()
    try:
        await existing.notify_savepoint()
        yield existing
    except BaseException as exc:
        try:
            with existing.acquire_guard():
                await savepoint.rollback()
        finally:
            existing.pop_rollback()
            existing._owner_task = prev_owner
        await existing.notify_rollback()
        raise_mapped(exc, only_db=True)
    else:
        flushed: list[AfterCommitFn] = []
        try:
            with existing.acquire_guard():
                await savepoint.commit()
        finally:
            flushed = existing.pop_commit()
            existing._owner_task = prev_owner
        await existing.notify_release()
        if flushed:
            await run_after_commit(flushed)


@contextlib.asynccontextmanager
async def open_root_tx(
    db: Any,
    conn: AsyncConnection,
    observers: tuple[TransactionObserver, ...],
    raise_mapped: Callable[..., None],
    translate_fn: Callable[[BaseException, str], BaseException],
) -> AsyncGenerator[TransactionScope]:
    """Open the outermost transaction; on commit, return the connection to the pool *before*
    running commit observers and ``after_commit`` callbacks (so DB-using callbacks can't
    deadlock a saturated pool while still holding the committed connection)."""
    try:
        sa_tx = await conn.begin()
    except BaseException as exc:
        await conn.close()
        if isinstance(exc, Exception):
            raise translate_fn(exc, db.dialect.name) from exc
        raise
    tx = TransactionScope(db, conn, observers)
    tokens = bind_db_tx(db.identity, tx)
    callbacks: list[AfterCommitFn] = []
    try:
        try:
            yield tx
            await sa_tx.commit()
            callbacks = tx.pop_commit()
        except BaseException as exc:
            try:
                if sa_tx.is_active:
                    await sa_tx.rollback()
            finally:
                tx.pop_rollback()
                reset_db_tx(tokens)
            await tx.notify_rollback()
            raise_mapped(exc, only_db=True)
    finally:
        await conn.close()
    reset_db_tx(tokens)
    await tx.notify_commit()
    await run_after_commit(callbacks)
