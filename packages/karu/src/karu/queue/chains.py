"""Job chains, batches, and batch repositories (Memory + Database)."""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, runtime_checkable

from karu._internal.protocols import Clock
from karu.queue.contracts import JobEnvelope, now_ts

type BatchCallback = Callable[[Batch], Awaitable[Any] | Any]
type ChainCatchCallback = Callable[[JobEnvelope, BaseException], Awaitable[Any] | Any]

__all__ = [
    "Batch",
    "BatchCallback",
    "BatchRepository",
    "Chain",
    "ChainCatchCallback",
    "MemoryBatchStore",
    "PendingBatch",
    "fire_batch_hooks",
]


async def _invoke(fn: Callable[..., Any] | None, *args: Any) -> None:
    if fn is None:
        return
    result = fn(*args)
    if inspect.isawaitable(result):
        await result


@dataclass(slots=True)
class Batch:
    """Snapshot of a job batch stored in a BatchRepository."""

    id: str
    name: str
    total_jobs: int
    pending_jobs: int
    failed_jobs: int
    failed_job_ids: tuple[str, ...] = ()
    options: dict[str, Any] = field(default_factory=dict)
    cancelled_at: float | None = None
    created_at: float = 0.0
    finished_at: float | None = None

    @property
    def processed_jobs(self) -> int:
        return max(0, self.total_jobs - self.pending_jobs)

    def progress(self) -> float:
        if self.total_jobs <= 0:
            return 100.0
        return (self.processed_jobs / self.total_jobs) * 100.0

    def cancelled(self) -> bool:
        return self.cancelled_at is not None

    def finished(self) -> bool:
        return self.finished_at is not None

    def has_failures(self) -> bool:
        return self.failed_jobs > 0

    def allows_failures(self) -> bool:
        return bool(self.options.get("allow_failures", False))


@runtime_checkable
class BatchRepository(Protocol):
    """Contract for persisting batch counters and lifecycle timestamps."""

    async def create(
        self,
        *,
        name: str,
        total_jobs: int,
        options: dict[str, Any] | None = None,
        batch_id: str | None = None,
        then_fn: BatchCallback | None = None,
        catch_fn: BatchCallback | None = None,
        finally_fn: BatchCallback | None = None,
    ) -> Batch: ...

    async def find(self, batch_id: str) -> Batch | None: ...

    async def record_success(self, batch_id: str) -> Batch | None: ...

    async def record_failure(self, batch_id: str, job_id: str) -> Batch | None: ...

    async def cancel(self, batch_id: str) -> Batch | None: ...

    async def delete(self, batch_id: str) -> bool: ...


async def fire_batch_hooks(
    batch: Batch,
    *,
    hooks: dict[str, tuple[BatchCallback | None, BatchCallback | None, BatchCallback | None]],
    first_failure: bool = False,
) -> None:
    entry = hooks.pop(batch.id, None) if batch.finished() else hooks.get(batch.id)
    if entry is None:
        return
    then_fn, catch_fn, finally_fn = entry
    if first_failure and catch_fn is not None:
        await _invoke(catch_fn, batch)
    if batch.finished():
        if batch.failed_jobs == 0 and not batch.cancelled():
            await _invoke(then_fn, batch)
        await _invoke(finally_fn, batch)


class MemoryBatchStore:
    """In-memory per-instance BatchRepository (zero globals)."""

    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock = clock
        self._batches: dict[str, Batch] = {}
        self._hooks: dict[
            str, tuple[BatchCallback | None, BatchCallback | None, BatchCallback | None]
        ] = {}

    async def create(
        self,
        *,
        name: str,
        total_jobs: int,
        options: dict[str, Any] | None = None,
        batch_id: str | None = None,
        then_fn: BatchCallback | None = None,
        catch_fn: BatchCallback | None = None,
        finally_fn: BatchCallback | None = None,
    ) -> Batch:
        now = now_ts(self._clock)
        bid = batch_id or uuid.uuid4().hex
        batch = Batch(
            id=bid,
            name=name,
            total_jobs=total_jobs,
            pending_jobs=total_jobs,
            failed_jobs=0,
            options=dict(options or {}),
            created_at=now,
            finished_at=now if total_jobs == 0 else None,
        )
        self._batches[bid] = batch
        self._hooks[bid] = (then_fn, catch_fn, finally_fn)
        if batch.finished():
            await fire_batch_hooks(batch, hooks=self._hooks)
        return replace(batch)

    async def find(self, batch_id: str) -> Batch | None:
        batch = self._batches.get(batch_id)
        return replace(batch) if batch is not None else None

    async def record_success(self, batch_id: str) -> Batch | None:
        batch = self._batches.get(batch_id)
        if batch is None:
            return None
        batch.pending_jobs = max(0, batch.pending_jobs - 1)
        if batch.pending_jobs == 0 and batch.finished_at is None:
            batch.finished_at = now_ts(self._clock)
        await fire_batch_hooks(batch, hooks=self._hooks)
        return replace(batch)

    async def record_failure(self, batch_id: str, job_id: str) -> Batch | None:
        batch = self._batches.get(batch_id)
        if batch is None:
            return None
        first_failure = batch.failed_jobs == 0
        batch.failed_jobs += 1
        batch.pending_jobs = max(0, batch.pending_jobs - 1)
        batch.failed_job_ids = (*batch.failed_job_ids, job_id)
        now = now_ts(self._clock)
        if not batch.allows_failures() and batch.cancelled_at is None:
            batch.cancelled_at = now
        if batch.pending_jobs == 0 and batch.finished_at is None:
            batch.finished_at = now
        await fire_batch_hooks(batch, hooks=self._hooks, first_failure=first_failure)
        return replace(batch)

    async def cancel(self, batch_id: str) -> Batch | None:
        batch = self._batches.get(batch_id)
        if batch is None:
            return None
        if batch.cancelled_at is None:
            batch.cancelled_at = now_ts(self._clock)
        return replace(batch)

    async def delete(self, batch_id: str) -> bool:
        self._hooks.pop(batch_id, None)
        return self._batches.pop(batch_id, None) is not None


class Chain:
    """Ordered sequence of jobs dispatched one after another on success."""

    def __init__(
        self,
        manager: Any,
        jobs: Sequence[Any],
        *,
        queue: str | None = None,
        connection: str | None = None,
        catch_fn: ChainCatchCallback | None = None,
    ) -> None:
        self._manager, self._jobs = manager, list(jobs)
        self._queue, self._connection, self._catch_fn = queue, connection, catch_fn

    def catch(self, fn: ChainCatchCallback) -> Chain:
        self._catch_fn = fn
        return self

    def on_queue(self, queue: str) -> Chain:
        self._queue = queue
        return self

    def on_connection(self, connection: str) -> Chain:
        self._connection = connection
        return self

    async def dispatch(self, *, after_commit: bool | None = None) -> JobEnvelope | None:
        return await self._manager.dispatch_chain(
            self._jobs, queue=self._queue, connection=self._connection,
            catch_fn=self._catch_fn, after_commit=after_commit,
        )  # fmt: skip


class PendingBatch:
    """Fluent builder for creating and dispatching a Batch of jobs."""

    def __init__(
        self,
        manager: Any,
        jobs: Sequence[Any],
        *,
        name: str = "",
        allow_failures: bool = False,
        queue: str | None = None,
        connection: str | None = None,
    ) -> None:
        self._manager = manager
        self._jobs = list(jobs)
        self._name = name
        self._allow_failures = allow_failures
        self._queue = queue
        self._connection = connection
        self._then_fn: BatchCallback | None = None
        self._catch_fn: BatchCallback | None = None
        self._finally_fn: BatchCallback | None = None

    def name(self, value: str) -> PendingBatch:
        self._name = value
        return self

    def allow_failures(self, allow: bool = True) -> PendingBatch:
        self._allow_failures = bool(allow)
        return self

    def on_queue(self, queue: str) -> PendingBatch:
        self._queue = queue
        return self

    def on_connection(self, connection: str) -> PendingBatch:
        self._connection = connection
        return self

    def then(self, fn: BatchCallback) -> PendingBatch:
        self._then_fn = fn
        return self

    def catch(self, fn: BatchCallback) -> PendingBatch:
        self._catch_fn = fn
        return self

    def finally_(self, fn: BatchCallback) -> PendingBatch:
        self._finally_fn = fn
        return self

    async def dispatch(self, *, after_commit: bool | None = None) -> Batch:
        return await self._manager.dispatch_batch(
            self._jobs, name=self._name, allow_failures=self._allow_failures,
            queue=self._queue, connection=self._connection,
            then_fn=self._then_fn, catch_fn=self._catch_fn,
            finally_fn=self._finally_fn, after_commit=after_commit,
        )  # fmt: skip
