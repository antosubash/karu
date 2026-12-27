"""Per-instance QueueManager orchestrating drivers, allowlist, unique locks, and hooks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from karu._internal.callables import await_if_needed
from karu._internal.protocols import Clock
from karu._internal.scope import after_commit as schedule_after_commit
from karu._internal.scope import current_tx
from karu.queue._manager_dispatch import (
    dispatch_batch_impl,
    dispatch_bulk_impl,
    dispatch_chain_impl,
    dispatch_single_impl,
)
from karu.queue._manager_helpers import (
    acquire_unique,
    assert_shared_cache,
    build_envelope,
    release_unique,
    retry_failed_impl,
)
from karu.queue.callbacks import run_callbacks, settle_batch_outcome
from karu.queue.chains import (
    Batch,
    BatchCallback,
    BatchOutcome,
    BatchRepository,
    Chain,
    ChainCatchCallback,
    MemoryBatchStore,
    PendingBatch,
)
from karu.queue.contracts import Failer, JobEnvelope, QueueCounts, Sizer, runs_inline
from karu.queue.drivers_local import SyncDriver
from karu.queue.failed import FailedJob
from karu.queue.job import JobRegistry

type QueueInterceptorFn = Callable[[str, Any], Any]

__all__ = ["QueueInterceptorFn", "QueueManager"]


class QueueManager:
    """Per-instance queue manager with explicit allowlist and zero global mutable state."""

    def __init__(
        self,
        drivers: Mapping[str, Any] | None = None,
        *,
        default: str = "default",
        registry: JobRegistry | None = None,
        cache: Any = None,
        batches: BatchRepository | None = None,
        events: Any = None,
        clock: Clock | None = None,
        app: Any = None,
        allow_local_cache_for_unique: bool = False,
        default_queue: str = "default",
        default_timeout: float = 60.0,
    ) -> None:
        self._default = default
        self._drivers: dict[str, Any] = dict(drivers) if drivers else {}
        if not self._drivers:
            self._drivers[default] = SyncDriver(self)
        self.registry: JobRegistry = registry if registry is not None else JobRegistry()
        self.cache = cache
        self.batches: BatchRepository = (
            batches if batches is not None else MemoryBatchStore(clock=clock)
        )
        self.events = events
        self.clock = clock
        self.app = app
        self._allow_local_cache_for_unique = bool(allow_local_cache_for_unique)
        self.default_queue = default_queue
        self.default_timeout = default_timeout
        self.interceptor: QueueInterceptorFn | None = None

    def set_interceptor(self, fn: QueueInterceptorFn | None) -> None:
        """Install or clear an instance-scoped push interceptor (used by QueueFake)."""
        self.interceptor = fn

    def register_driver(self, name: str, driver: Any) -> None:
        self._drivers[name] = driver

    def register_job(self, job_cls_or_fn: Any, *, name: str | None = None) -> Any:
        return self.registry.register(job_cls_or_fn, name=name)

    def register_callback(self, fn: Any, *, name: str | None = None) -> Any:
        """Allowlist a batch/chain callback function by name; returns ``fn`` (decorator-safe)."""
        if self.registry.function_name(fn) is None:
            self.registry.register(fn, name=name)
        return fn

    def driver_names(self) -> tuple[str, ...]:
        return tuple(self._drivers)

    @property
    def default_connection(self) -> str:
        return self._default

    def use(self, connection: str | None = None) -> Any:
        target = self._default if connection is None else connection
        drv = self._drivers.get(target)
        if drv is None:
            raise KeyError(f"Unknown queue connection: {target!r}.")
        return drv

    def connection_of(self, driver: Any) -> str:
        """Return the name ``driver`` is registered under."""
        return next((n for n, drv in self._drivers.items() if drv is driver), self._default)

    def runs_inline(self, connection: str | None = None) -> bool:
        """Whether a push to ``connection`` runs the job before it returns."""
        return runs_inline(self._drivers.get(connection or self._default))

    def _build_envelope(
        self,
        job_obj: Any,
        *,
        queue: str | None = None,
        delay: float | None = None,
        chain: tuple[dict[str, Any], ...] = (),
        chain_id: str | None = None,
        batch_id: str | None = None,
    ) -> tuple[JobEnvelope, bool]:
        return build_envelope(
            self.registry,
            job_obj,
            clock=self.clock,
            queue=queue,
            delay=delay,
            chain=chain,
            chain_id=chain_id,
            batch_id=batch_id,
            default_queue=self.default_queue,
            default_timeout=self.default_timeout,
        )

    async def acquire_unique_lock(
        self, envelope: JobEnvelope, *, driver: Any = None
    ) -> JobEnvelope | None:
        """Return ``envelope`` holding its unique lock, if it has one; None when it is taken."""
        return await acquire_unique(
            self.cache,
            envelope,
            driver=driver,
            allow_local_cache=self._allow_local_cache_for_unique,
        )

    def require_shared_cache(self, driver: Any, feature: str) -> None:
        """Raise unless the cache can hold job state for every worker of ``driver``."""
        assert_shared_cache(
            self.cache, driver, feature, allow_local_cache=self._allow_local_cache_for_unique
        )

    async def release_unique_lock(self, envelope: JobEnvelope) -> None:
        await release_unique(self.cache, envelope)

    async def emit_event(self, event: Any) -> None:
        if self.events is None:
            return
        await await_if_needed(self.events.dispatch(event))

    async def handle_chain_failure(
        self, envelope: JobEnvelope, err: BaseException, *, connection: str | None = None
    ) -> None:
        """Run the chain's JSON-encoded catch callbacks (works on any worker process)."""
        if envelope.chain_catch:
            await run_callbacks(
                self, envelope.chain_catch, (envelope, err),
                where="Chain catch", connection=connection, queue=envelope.queue,
            )  # fmt: skip

    async def settle_batch(
        self, outcome: BatchOutcome | None, *, error: BaseException | None = None
    ) -> None:
        """Fire batch callbacks for the transitions this caller atomically claimed."""
        if outcome is None or not (outcome.first_failure or outcome.finished_now):
            return
        await settle_batch_outcome(self, outcome, error=error)

    async def push_raw_envelope(
        self, envelope: JobEnvelope, *, connection: str | None = None
    ) -> str:
        drv = self.use(connection)
        return str(await drv.push(envelope))

    async def _run_maybe_after_commit(
        self, fn: Callable[[], Awaitable[Any] | Any], *, use_after_commit: bool
    ) -> Any:
        deferred = use_after_commit and current_tx() is not None
        return await await_if_needed(schedule_after_commit(fn) if deferred else fn())

    async def dispatch(
        self,
        job_obj: Any,
        *,
        queue: str | None = None,
        delay: float | None = None,
        connection: str | None = None,
        after_commit: bool | None = None,
    ) -> JobEnvelope | None:
        return await dispatch_single_impl(
            self,
            job_obj,
            queue=queue,
            delay=delay,
            connection=connection,
            after_commit=after_commit,
        )

    async def dispatch_sync(self, job_obj: Any, *, queue: str | None = None) -> Any:
        from karu.queue.worker import execute_envelope

        env, _ = self._build_envelope(job_obj, queue=queue)
        updated = replace(env, attempts=1, debounce_key=None)
        return await execute_envelope(
            self, updated, driver=None, receipt_id=None, connection="sync", rethrow=True
        )

    async def bulk(
        self,
        jobs: Sequence[Any],
        *,
        queue: str | None = None,
        delay: float | None = None,
        connection: str | None = None,
        after_commit: bool | None = None,
    ) -> list[JobEnvelope]:
        return await dispatch_bulk_impl(
            self, jobs, queue=queue, delay=delay, connection=connection, after_commit=after_commit
        )

    def chain(
        self,
        jobs: Sequence[Any],
        *,
        queue: str | None = None,
        connection: str | None = None,
        catch_fn: ChainCatchCallback | Any | None = None,
    ) -> Chain:
        return Chain(self, jobs, queue=queue, connection=connection, catch_fn=catch_fn)

    async def dispatch_chain(
        self,
        jobs: Sequence[Any],
        *,
        queue: str | None = None,
        connection: str | None = None,
        catch_fn: ChainCatchCallback | Sequence[Any] | None = None,
        after_commit: bool | None = None,
    ) -> JobEnvelope | None:
        return await dispatch_chain_impl(
            self,
            jobs,
            queue=queue,
            connection=connection,
            catch_fn=catch_fn,
            after_commit=after_commit,
        )

    def batch(
        self,
        jobs: Sequence[Any],
        *,
        name: str = "",
        allow_failures: bool = False,
        queue: str | None = None,
        connection: str | None = None,
    ) -> PendingBatch:
        return PendingBatch(
            self, jobs, name=name, allow_failures=allow_failures, queue=queue, connection=connection
        )

    async def dispatch_batch(
        self,
        jobs: Sequence[Any],
        *,
        name: str = "",
        allow_failures: bool = False,
        queue: str | None = None,
        connection: str | None = None,
        then_fn: BatchCallback | Sequence[Any] | None = None,
        catch_fn: BatchCallback | Sequence[Any] | None = None,
        finally_fn: BatchCallback | Sequence[Any] | None = None,
        after_commit: bool | None = None,
    ) -> Batch:
        batch: Batch = await dispatch_batch_impl(
            self, jobs, name=name, allow_failures=allow_failures, queue=queue,
            connection=connection, then_fn=then_fn, catch_fn=catch_fn,
            finally_fn=finally_fn, after_commit=after_commit,
        )  # fmt: skip
        return batch

    async def retry_failed(self, fail_uuid: str, *, connection: str | None = None) -> JobEnvelope:
        return await retry_failed_impl(self, fail_uuid, connection=connection)

    async def failed_jobs(
        self, *, limit: int | None = None, connection: str | None = None
    ) -> list[FailedJob]:
        """Return the failed jobs that a connection stores, the newest first."""
        drv = self.use(connection)
        if not isinstance(drv, Failer):
            return []
        if limit is not None and callable(latest := getattr(drv, "latest_failed", None)):
            records = await latest(limit)
        else:
            records = (await drv.failed_jobs())[::-1][:limit]
        return [FailedJob.from_record(record) for record in records]

    async def find_failed(
        self, fail_uuid: str, *, connection: str | None = None
    ) -> FailedJob | None:
        """Return one failed job, or None if the connection doesn't have it."""
        drv = self.use(connection)
        record = await drv.find_failed(fail_uuid) if isinstance(drv, Failer) else None
        return FailedJob.from_record(record) if record is not None else None

    async def forget_failed(self, fail_uuid: str, *, connection: str | None = None) -> bool:
        """Delete the record of a failed job. False if the connection doesn't have it."""
        drv = self.use(connection)
        return isinstance(drv, Failer) and await drv.forget_failed(fail_uuid)

    async def pending_count(
        self, queue: str | None = None, *, connection: str | None = None
    ) -> int:
        drv, target = self.use(connection), queue or self.default_queue
        if callable(pending_fn := getattr(drv, "pending_count", None)):
            return max(0, int(await pending_fn(target)))
        return max(0, int(await drv.size(target))) if isinstance(drv, Sizer) else 0

    async def waiting_since(self, *, connection: str | None = None) -> dict[str, datetime]:
        """Return since when each queue has had a job that no worker took.

        Queues where nothing waits, and jobs that are delayed until later, are left out. A time
        long ago means that no worker reads that queue, or that there are too few.
        """
        if not callable(waiting := getattr(self.use(connection), "waiting_since", None)):
            return {}
        return {
            queue: datetime.fromtimestamp(since, UTC) for queue, since in (await waiting()).items()
        }

    async def counts(self, *, connection: str | None = None) -> dict[str, QueueCounts]:
        """Return how many jobs wait, are delayed and run in each queue that has any.

        It is empty for a driver that can't tell, such as ``sync``.
        """
        counts_fn = getattr(self.use(connection), "counts", None)
        return await counts_fn() if callable(counts_fn) else {}

    async def failed_count(self, *, connection: str | None = None) -> int:
        drv = self.use(connection)
        if callable(count_fn := getattr(drv, "failed_count", None)):
            return max(0, int(await count_fn()))
        return len(await drv.failed_jobs()) if isinstance(drv, Failer) else 0
