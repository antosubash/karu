"""Transaction scope, savepoint callback stack, task ownership, and concurrency guard."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection

from karu._internal.scope import after_commit_callbacks, bind_tx, current_tx, reset_tx
from karu.db.errors import DBError, TransactionConcurrencyError, translate_db_error
from karu.db.tx_context import (
    bind_db_tx,
    get_db_tx,
    is_writer_forced,
    mark_sticky,
    reset_db_tx,
    run_after_commit,
    run_in_tx,
    writer,
)
from karu.db.types import TransactionObserver

__all__ = [
    "TransactionScope",
    "bind_db_tx",
    "get_db_tx",
    "in_transaction",
    "is_writer_forced",
    "mark_sticky",
    "observe_transaction",
    "open_root_tx",
    "open_savepoint",
    "reset_db_tx",
    "run_after_commit",
    "run_in_tx",
    "writer",
]

type AfterCommitFn = Callable[[], Awaitable[Any] | Any]


def _current_task() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


#: How long a request in a test waits for the others, which may be waiting for it.
_TURN_SECONDS = 30.0

#: The turns on transactions of tests that this task, or one that started it, has had.
_turns: contextvars.ContextVar[tuple[object, ...]] = contextvars.ContextVar(
    "karu_test_tx_turns", default=()
)


class TransactionScope:
    """Tracks one active connection's transaction/savepoint stack, ownership, and hooks."""

    __slots__ = (
        "_after_commit_stack",
        "_in_use",
        "_in_use_by",
        "_lock",
        "_observers",
        "_owner_task",
        "_turn",
        "as_committed",
        "closed",
        "conn",
        "db",
        "depth",
        "is_replica",
        "statement_savepoints",
        "undone_savepoints",
    )

    def __init__(
        self,
        db: Any,
        conn: AsyncConnection,
        observers: tuple[TransactionObserver, ...] = (),
        *,
        is_replica: bool = False,
    ) -> None:
        self.db = db
        self.conn = conn
        self.is_replica = is_replica
        self.undone_savepoints: set[Any] = set()
        self.depth: int = 1
        self._in_use: bool = False
        self._in_use_by: asyncio.Task[Any] | None = None
        self._lock: asyncio.Lock | None = None
        self._turn: object | None = None
        self._owner_task: asyncio.Task[Any] | None = None
        self._after_commit_stack: list[list[AfterCommitFn]] = [[]]
        self._observers: list[TransactionObserver] = list(observers)
        self.as_committed: bool = False
        self.closed: bool = False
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
        self._in_use, self._in_use_by = True, _current_task()
        try:
            yield
        finally:
            self._in_use, self._in_use_by = False, None

    def is_busy_here(self) -> bool:
        """Return True if this task holds the guard."""
        return self._in_use and self._in_use_by is _current_task()

    @contextlib.contextmanager
    def operation_guard(self) -> Generator[None]:
        """Guard one statement. Enter it inside ``turn()``."""
        if self.undone_savepoints:
            raise DBError(
                "A failed statement undid this `session.begin_nested()` block. "
                "Leave the block before you use the database again."
            )
        with self.acquire_guard():
            yield

    def _has_turn(self) -> bool:
        return self._turn is not None and any(turn is self._turn for turn in _turns.get())

    def turn(self) -> contextlib.AbstractAsyncContextManager[None]:
        """Under ``RefreshDatabase``, wait until no other request uses the test's transaction.

        Every request in a test shares that transaction. Outside such a test, concurrent use is a
        mistake in the app and raises ``TransactionConcurrencyError``.

        A task that was started by the one whose turn it is doesn't wait, because that one may be
        waiting for it. It gets the same error as outside a test.
        """
        if not self.as_committed or self._has_turn():
            return contextlib.nullcontext()
        return self._wait_for_turn()

    @contextlib.asynccontextmanager
    async def _wait_for_turn(self) -> AsyncGenerator[None]:
        if self._lock is None:
            self._lock = asyncio.Lock()
        try:
            async with asyncio.timeout(_TURN_SECONDS):
                await self._lock.acquire()
        except TimeoutError:
            raise TransactionConcurrencyError(
                "Another request in this test has had a transaction open for too long. "
                "They share one connection, so the two may be waiting for each other."
            ) from None
        self._turn = object()
        token = _turns.set((*_turns.get(), self._turn))
        try:
            yield
        finally:
            _turns.reset(token)
            self._turn = None
            self._lock.release()

    def push_level(self) -> None:
        self.check_owner()
        self.depth += 1
        self._after_commit_stack.append([])

    def pop_commit(self) -> list[AfterCommitFn]:
        """Pop the current level on commit, merging inner callbacks up or draining at root."""
        self.check_owner()
        level_callbacks = self._after_commit_stack.pop()
        self.depth -= 1
        if self.depth == 0 or (self.as_committed and self.depth == 1):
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
        if self.as_committed and not self._has_turn():
            return fn()  # what other requests have open doesn't concern this one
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

    def observer_hooks(self, hook: str) -> list[AfterCommitFn]:
        return [getattr(obs, hook) for obs in self._observers]

    async def _notify(self, hook: str) -> None:
        for fn in self.observer_hooks(hook):
            res = fn()
            if inspect.isawaitable(res):
                await res

    async def notify_savepoint(self) -> None:
        await self._notify("on_savepoint")

    async def notify_rollback(self) -> None:
        await self._notify("on_rollback")

    async def notify_release(self) -> None:
        await self._notify("on_release")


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
) -> AsyncGenerator[TransactionScope]:
    """Open a task-owned nested SAVEPOINT on an active TransactionScope."""
    flushed: list[AfterCommitFn] = []
    async with existing.turn(), _savepoint(existing, flushed):
        tx_token = bind_tx(existing)
        try:
            # What runs in here isn't committed yet, also when a commit callback opened it.
            with after_commit_callbacks(False):
                yield existing
        finally:
            reset_tx(tx_token)
    await run_after_commit([*existing.observer_hooks("on_release"), *flushed])


@contextlib.asynccontextmanager
async def _savepoint(
    existing: TransactionScope, flushed: list[AfterCommitFn]
) -> AsyncGenerator[None]:
    existing.check_owner()
    prev_owner = existing._owner_task
    task = _current_task()
    with existing.acquire_guard():
        savepoint = await existing.conn.begin_nested()
    existing._owner_task = task
    existing.push_level()
    try:
        await existing.notify_savepoint()
        yield
    except BaseException as exc:
        try:
            with existing.acquire_guard():
                await savepoint.rollback()
        finally:
            existing.pop_rollback()
            existing.db.forget_column_types()
            existing._owner_task = prev_owner
        await existing.notify_rollback()
        existing.db._raise_mapped(exc)
    else:
        try:
            with existing.acquire_guard():
                await savepoint.commit()
        finally:
            flushed += existing.pop_commit()
            existing._owner_task = prev_owner


@contextlib.asynccontextmanager
async def open_root_tx(
    db: Any,
    conn: AsyncConnection,
    release: Callable[[], Awaitable[None]],
) -> AsyncGenerator[TransactionScope]:
    """Open the root tx; ``release`` its connection before commit hooks (avoids pool deadlock)."""
    try:
        sa_tx = await conn.begin()
    except BaseException as exc:
        await release()
        if isinstance(exc, Exception):
            raise translate_db_error(exc, db.dialect.name) from exc
        raise
    tx = TransactionScope(db, conn, tuple(db._observers))
    tokens = bind_db_tx(db.identity, tx)
    callbacks: list[AfterCommitFn] = []
    try:
        try:
            with after_commit_callbacks(False):
                yield tx
            await sa_tx.commit()
            callbacks = tx.pop_commit()
        except BaseException as exc:
            try:
                if sa_tx.is_active:
                    await sa_tx.rollback()
            finally:
                tx.pop_rollback()
                db.forget_column_types()
                reset_db_tx(tokens)
            await tx.notify_rollback()
            db._raise_mapped(exc)
        reset_db_tx(tokens)
    finally:
        tx.closed = True
        await release()  # when cancelled, the callbacks are too
    await run_after_commit([*tx.observer_hooks("on_commit"), *callbacks])
