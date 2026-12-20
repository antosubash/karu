"""Job chains, batches, batch outcomes, and the in-memory batch repository."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, runtime_checkable

from karu._internal.protocols import Clock
from karu.queue.contracts import JobEnvelope, now_ts

type BatchCallback = Callable[..., Awaitable[Any] | Any]
type ChainCatchCallback = Callable[..., Awaitable[Any] | Any]

__all__ = [
    "Batch",
    "BatchCallback",
    "BatchOutcome",
    "BatchRepository",
    "Chain",
    "ChainCatchCallback",
    "MemoryBatchStore",
    "PendingBatch",
]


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


@dataclass(frozen=True, slots=True)
class BatchOutcome:
    """Result of recording one job outcome: the snapshot plus transitions this call won.

    ``first_failure`` and ``finished_now`` are each True for exactly one caller across all
    processes (the repository claims them atomically), so each callback is claimed by exactly one
    worker (at-most-once: not re-run if that worker dies mid-callback).
    """

    batch: Batch
    first_failure: bool = False
    finished_now: bool = False


@runtime_checkable
class BatchRepository(Protocol):
    """Contract for persisting batch counters and claiming lifecycle transitions atomically."""

    async def create(
        self,
        *,
        name: str,
        total_jobs: int,
        options: dict[str, Any] | None = None,
        batch_id: str | None = None,
    ) -> Batch: ...

    async def find(self, batch_id: str) -> Batch | None: ...

    async def record_success(self, batch_id: str) -> BatchOutcome | None: ...

    async def record_failure(self, batch_id: str, job_id: str) -> BatchOutcome | None: ...

    async def cancel(self, batch_id: str) -> Batch | None: ...

    async def delete(self, batch_id: str) -> bool: ...


class MemoryBatchStore:
    """In-memory per-instance BatchRepository (zero globals, single process only)."""

    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock = clock
        self._batches: dict[str, Batch] = {}

    async def create(
        self,
        *,
        name: str,
        total_jobs: int,
        options: dict[str, Any] | None = None,
        batch_id: str | None = None,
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
        return replace(batch)

    async def find(self, batch_id: str) -> Batch | None:
        batch = self._batches.get(batch_id)
        return replace(batch) if batch is not None else None

    def _claim_finish(self, batch: Batch) -> bool:
        if batch.pending_jobs == 0 and batch.finished_at is None:
            batch.finished_at = now_ts(self._clock)
            return True
        return False

    async def record_success(self, batch_id: str) -> BatchOutcome | None:
        batch = self._batches.get(batch_id)
        if batch is None:
            return None
        batch.pending_jobs = max(0, batch.pending_jobs - 1)
        finished_now = self._claim_finish(batch)
        return BatchOutcome(replace(batch), finished_now=finished_now)

    async def record_failure(self, batch_id: str, job_id: str) -> BatchOutcome | None:
        batch = self._batches.get(batch_id)
        if batch is None:
            return None
        batch.failed_jobs += 1
        batch.pending_jobs = max(0, batch.pending_jobs - 1)
        batch.failed_job_ids = (*batch.failed_job_ids, job_id)
        if not batch.allows_failures() and batch.cancelled_at is None:
            batch.cancelled_at = now_ts(self._clock)
        finished_now = self._claim_finish(batch)
        return BatchOutcome(
            replace(batch), first_failure=batch.failed_jobs == 1, finished_now=finished_now
        )

    async def cancel(self, batch_id: str) -> Batch | None:
        batch = self._batches.get(batch_id)
        if batch is None:
            return None
        if batch.cancelled_at is None:
            batch.cancelled_at = now_ts(self._clock)
        return replace(batch)

    async def delete(self, batch_id: str) -> bool:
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
        catch_fn: ChainCatchCallback | Any | None = None,
    ) -> None:
        self._manager, self._jobs = manager, list(jobs)
        self._queue, self._connection = queue, connection
        self._catch: list[Any] = [] if catch_fn is None else [catch_fn]

    def catch(self, *callbacks: ChainCatchCallback | Any) -> Chain:
        """Add catch callbacks: registered functions ``fn(envelope, err)`` or job instances."""
        self._catch.extend(callbacks)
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
            catch_fn=tuple(self._catch), after_commit=after_commit,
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
        self._callbacks: dict[str, list[Any]] = {"then": [], "catch": [], "finally": []}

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

    def then(self, *callbacks: BatchCallback | Any) -> PendingBatch:
        """Run when every job succeeded: registered ``fn(batch)`` or job instances."""
        self._callbacks["then"].extend(callbacks)
        return self

    def catch(self, *callbacks: BatchCallback | Any) -> PendingBatch:
        """Run once on the first failure: registered ``fn(batch[, err])`` or job instances."""
        self._callbacks["catch"].extend(callbacks)
        return self

    def finally_(self, *callbacks: BatchCallback | Any) -> PendingBatch:
        """Run once when the batch finishes: registered ``fn(batch)`` or job instances."""
        self._callbacks["finally"].extend(callbacks)
        return self

    async def dispatch(self, *, after_commit: bool | None = None) -> Batch:
        return await self._manager.dispatch_batch(
            self._jobs, name=self._name, allow_failures=self._allow_failures,
            queue=self._queue, connection=self._connection,
            then_fn=tuple(self._callbacks["then"]),
            catch_fn=tuple(self._callbacks["catch"]),
            finally_fn=tuple(self._callbacks["finally"]), after_commit=after_commit,
        )  # fmt: skip
