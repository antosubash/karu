"""Per-instance QueueManager orchestrating drivers, allowlist, unique locks, and hooks."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from karu._internal.protocols import Clock
from karu._internal.scope import after_commit as schedule_after_commit
from karu._internal.scope import current_tx
from karu.queue._manager_helpers import (
    acquire_unique,
    build_envelope,
    dispatch_batch_impl,
    dispatch_bulk_impl,
    dispatch_chain_impl,
    release_unique,
)
from karu.queue.chains import (
    Batch,
    BatchCallback,
    BatchRepository,
    Chain,
    ChainCatchCallback,
    MemoryBatchStore,
    PendingBatch,
)
from karu.queue.contracts import Failer, JobEnvelope, QueueError, now_ts
from karu.queue.drivers_local import SyncDriver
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
        self.interceptor: QueueInterceptorFn | None = None
        self._chain_catch_hooks: dict[str, ChainCatchCallback] = {}

    def set_interceptor(self, fn: QueueInterceptorFn | None) -> None:
        """Install or clear an instance-scoped push interceptor (used by QueueFake)."""
        self.interceptor = fn

    def register_driver(self, name: str, driver: Any) -> None:
        self._drivers[name] = driver

    def register_job(self, job_cls_or_fn: Any, *, name: str | None = None) -> Any:
        return self.registry.register(job_cls_or_fn, name=name)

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

    def _build_envelope(
        self,
        job_obj: Any,
        *,
        queue: str | None = None,
        delay: float | None = None,
        chain: tuple[dict[str, Any], ...] = (),
        batch_id: str | None = None,
    ) -> tuple[JobEnvelope, bool, float, bool]:
        return build_envelope(
            self.registry,
            job_obj,
            clock=self.clock,
            queue=queue,
            delay=delay,
            chain=chain,
            batch_id=batch_id,
        )

    async def _acquire_unique(self, env: JobEnvelope, unique_for: float) -> JobEnvelope | None:
        return await acquire_unique(self.cache, env, unique_for)

    async def release_unique_lock(self, envelope: JobEnvelope) -> None:
        await release_unique(self.cache, envelope)

    async def emit_event(self, event: Any) -> None:
        if self.events is None:
            return
        res = self.events.dispatch(event)
        if inspect.isawaitable(res):
            await res

    def register_chain_catch(self, chain_id: str, fn: ChainCatchCallback) -> None:
        self._chain_catch_hooks[chain_id] = fn

    async def handle_chain_failure(self, envelope: JobEnvelope, err: BaseException) -> None:
        if not envelope.chain:
            return
        chain_id = envelope.chain[0].get("_chain_id")
        if not isinstance(chain_id, str):
            return
        fn = self._chain_catch_hooks.pop(chain_id, None)
        if fn is None:
            return
        res = fn(envelope, err)
        if inspect.isawaitable(res):
            await res

    async def push_raw_envelope(
        self, envelope: JobEnvelope, *, connection: str | None = None
    ) -> str:
        drv = self.use(connection)
        return str(await drv.push(envelope))

    async def _run_maybe_after_commit(
        self, fn: Callable[[], Awaitable[Any] | Any], *, use_after_commit: bool
    ) -> Any:
        if use_after_commit and current_tx() is not None:
            schedule_after_commit(fn)
            return None
        res = fn()
        if inspect.isawaitable(res):
            return await res
        return res

    async def dispatch(
        self,
        job_obj: Any,
        *,
        queue: str | None = None,
        delay: float | None = None,
        connection: str | None = None,
        after_commit: bool | None = None,
    ) -> JobEnvelope | None:
        env, unique, unique_for, default_after_commit = self._build_envelope(
            job_obj, queue=queue, delay=delay
        )
        should_defer = default_after_commit if after_commit is None else bool(after_commit)
        target_conn = self._default if connection is None else connection

        async def _commit_push() -> JobEnvelope | None:
            if self.interceptor is not None:
                self.interceptor(
                    "push", {"job": job_obj, "envelope": env, "connection": target_conn}
                )
                return env
            final_env = env
            if unique:
                acquired = await self._acquire_unique(env, unique_for)
                if acquired is None:
                    return None
                final_env = acquired
            await self.use(target_conn).push(final_env)
            return final_env

        return await self._run_maybe_after_commit(_commit_push, use_after_commit=should_defer)

    async def dispatch_sync(self, job_obj: Any, *, queue: str | None = None) -> Any:
        from karu.queue.worker import execute_envelope

        env, _, _, _ = self._build_envelope(job_obj, queue=queue)
        updated = replace(env, attempts=1)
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
        catch_fn: ChainCatchCallback | None = None,
    ) -> Chain:
        return Chain(self, jobs, queue=queue, connection=connection, catch_fn=catch_fn)

    async def dispatch_chain(
        self,
        jobs: Sequence[Any],
        *,
        queue: str | None = None,
        connection: str | None = None,
        catch_fn: ChainCatchCallback | None = None,
    ) -> JobEnvelope | None:
        return await dispatch_chain_impl(
            self, jobs, queue=queue, connection=connection, catch_fn=catch_fn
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
        then_fn: BatchCallback | None = None,
        catch_fn: BatchCallback | None = None,
        finally_fn: BatchCallback | None = None,
    ) -> Batch:
        batch: Batch = await dispatch_batch_impl(
            self,
            jobs,
            name=name,
            allow_failures=allow_failures,
            queue=queue,
            connection=connection,
            then_fn=then_fn,
            catch_fn=catch_fn,
            finally_fn=finally_fn,
        )
        return batch

    async def retry_failed(self, fail_uuid: str, *, connection: str | None = None) -> JobEnvelope:
        drv = self.use(connection)
        if not isinstance(drv, Failer):
            raise QueueError(f"Connection {connection or self._default!r} does not store failures.")
        record = await drv.find_failed(fail_uuid)
        if record is None:
            raise QueueError(f"Failed job {fail_uuid!r} not found.")
        env = JobEnvelope.from_json(str(record["payload"]))
        requeued = replace(env, attempts=0, available_at=now_ts(self.clock))
        target_conn = str(record.get("connection") or connection or self._default)
        await self.use(target_conn).push(requeued)
        await drv.forget_failed(fail_uuid)
        return requeued
