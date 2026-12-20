"""Bounded async queue Worker and shared envelope execution pipeline."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from karu._internal.scope import _find_reporter, enter_unit, set_hidden_log_attrs
from karu.queue._worker_exec import (
    advance_chain,
    backoff_delay,
    execute_job_body,
    fail_job,
    handle_deserialize_error,
    log_job_event,
)
from karu.queue.contracts import (
    JobEnvelope,
    JobProcessed,
    JobProcessing,
    JobReleasedError,
    JobTimeoutError,
    UnknownJobError,
)

__all__ = ["Worker", "execute_envelope"]


async def execute_envelope(
    manager: Any,
    envelope: JobEnvelope,
    *,
    driver: Any = None,
    receipt_id: str | None = None,
    connection: str = "default",
    rethrow: bool = False,
    executor: ThreadPoolExecutor | None = None,
    on_outcome: Callable[[str], None] | None = None,
) -> Any:
    """Execute one dequeued JobEnvelope with UnitScope isolation, hooks, retries, and chains."""
    async with enter_unit(manager.app, clock=manager.clock) as unit:
        try:
            job_obj = manager.registry.deserialize(envelope.job_name, envelope.payload)
        except (UnknownJobError, TypeError, ValueError, KeyError) as exc:
            await handle_deserialize_error(
                manager,
                envelope,
                exc,
                driver=driver,
                receipt_id=receipt_id,
                connection=connection,
                rethrow=rethrow,
            )
            if on_outcome is not None:
                on_outcome("failed")
            return None

        if envelope.batch_id is not None:
            batch = await manager.batches.find(envelope.batch_id)
            if batch is not None and batch.cancelled():
                if driver is not None and receipt_id is not None:
                    await driver.ack(receipt_id)
                await manager.release_unique_lock(envelope)
                await manager.batches.record_success(envelope.batch_id)
                if on_outcome is not None:
                    on_outcome("succeeded")
                return None

        await manager.emit_event(JobProcessing(envelope=envelope, job=job_obj))
        can_retry = (
            driver is not None
            and receipt_id is not None
            and bool(getattr(driver, "supports_retry", True))
        )

        async def _drain_body_finishers() -> None:
            if unit.finisher is not None:
                await unit.finisher.drain(_find_reporter(manager.app))

        try:
            token = set_hidden_log_attrs(envelope.hidden_log_attrs)
            try:
                result = await execute_job_body(job_obj, envelope, executor=executor)
            finally:
                set_hidden_log_attrs(())
                del token
        except JobReleasedError as rel:
            await _drain_body_finishers()
            if can_retry:
                await driver.release(receipt_id, envelope, delay=rel.delay)
            else:
                await manager.release_unique_lock(envelope)
            log_job_event(manager, "debug", "queue.job.released", envelope, delay=rel.delay)
            await manager.emit_event(JobProcessed(envelope=envelope, job=job_obj, err=rel))
            if on_outcome is not None:
                on_outcome("released")
            return None
        except BaseException as exc:
            if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                raise
            await _drain_body_finishers()
            err: BaseException = (
                JobTimeoutError(f"Job {envelope.job_name!r} timed out after {envelope.timeout}s.")
                if isinstance(exc, TimeoutError)
                else exc
            )
            if can_retry and envelope.attempts < envelope.max_tries:
                delay = backoff_delay(envelope)
                await driver.release(receipt_id, envelope, delay=delay)
                log_job_event(
                    manager, "warning", "queue.job.retrying", envelope,
                    delay=delay, error=f"{type(err).__name__}: {err}",
                )  # fmt: skip
                outcome = "released"
            else:
                await fail_job(
                    manager,
                    envelope,
                    err,
                    driver=driver,
                    receipt_id=receipt_id,
                    connection=connection,
                )
                log_job_event(
                    manager, "warning", "queue.job.failed", envelope,
                    error=f"{type(err).__name__}: {err}",
                )  # fmt: skip
                outcome = "failed"
            await manager.emit_event(JobProcessed(envelope=envelope, job=job_obj, err=err))
            if on_outcome is not None:
                on_outcome(outcome)
            if rethrow:
                raise err from exc
            return None

        await _drain_body_finishers()
        if driver is not None and receipt_id is not None:
            await driver.ack(receipt_id)
        await manager.release_unique_lock(envelope)
        await advance_chain(manager, envelope, connection=connection)
        if envelope.batch_id is not None:
            await manager.batches.record_success(envelope.batch_id)
        await manager.emit_event(JobProcessed(envelope=envelope, job=job_obj, err=None))
        if on_outcome is not None:
            on_outcome("succeeded")
        return result


class Worker:
    """Bounded concurrent queue worker with adaptive polling backoff and graceful drain."""

    def __init__(
        self,
        manager: Any,
        *,
        queues: Sequence[str] = ("default",),
        connection: str | None = None,
        concurrency: int = 1,
        max_jobs: int | None = None,
        once: bool = False,
        stop_when_empty: bool = False,
        min_sleep: float = 0.02,
        max_sleep: float = 0.5,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        if concurrency < 1:
            raise ValueError("Worker concurrency must be >= 1.")
        self._manager = manager
        self._queues = tuple(queues)
        self._connection = connection if connection is not None else manager.default_connection
        self._concurrency = int(concurrency)
        self._max_jobs = max_jobs
        self._once = bool(once)
        self._stop_when_empty = bool(stop_when_empty)
        self._min_sleep = max(0.001, float(min_sleep))
        self._max_sleep = max(self._min_sleep, float(max_sleep))
        self._stop_event = stop_event if stop_event is not None else asyncio.Event()
        self.succeeded_count: int = 0
        self.failed_count: int = 0
        self.released_count: int = 0

    def _record_outcome(self, outcome: str) -> None:
        if outcome == "failed":
            self.failed_count += 1
        elif outcome == "released":
            self.released_count += 1
        else:
            self.succeeded_count += 1

    @property
    def stop_event(self) -> asyncio.Event:
        return self._stop_event

    def stop(self) -> None:
        self._stop_event.set()

    async def _sleep_or_stop(self, delay: float) -> None:
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
        except TimeoutError:
            return

    async def _run_one(
        self,
        driver: Any,
        receipt_id: str,
        envelope: JobEnvelope,
        executor: ThreadPoolExecutor,
    ) -> None:
        await execute_envelope(
            self._manager,
            envelope,
            driver=driver,
            receipt_id=receipt_id,
            connection=self._connection,
            rethrow=False,
            executor=executor,
            on_outcome=self._record_outcome,
        )

    async def run(self) -> int:
        driver = self._manager.use(self._connection)
        self.succeeded_count, self.failed_count, self.released_count = 0, 0, 0
        processed, claimed = 0, 0
        sleep_delay = self._min_sleep
        in_flight: set[asyncio.Task[None]] = set()
        limit = 1 if self._once else self._max_jobs
        executor = ThreadPoolExecutor(max_workers=self._concurrency, thread_name_prefix="karu-q")
        try:
            while not self._stop_event.is_set():
                if limit is not None and claimed >= limit:
                    break
                while (
                    not self._stop_event.is_set()
                    and len(in_flight) < self._concurrency
                    and (limit is None or claimed < limit)
                ):
                    popped = await driver.pop(self._queues)
                    if popped is None:
                        break
                    receipt_id, envelope = popped
                    claimed += 1
                    sleep_delay = self._min_sleep
                    task = asyncio.create_task(
                        self._run_one(driver, receipt_id, envelope, executor)
                    )
                    in_flight.add(task)
                if not in_flight:
                    if self._once or self._stop_when_empty:
                        break
                    await self._sleep_or_stop(sleep_delay)
                    sleep_delay = min(self._max_sleep, sleep_delay * 2.0)
                    continue
                done, in_flight = await asyncio.wait(in_flight, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    await task
                    processed += 1
        finally:
            try:
                if in_flight:
                    results = await asyncio.gather(*in_flight, return_exceptions=True)
                    for res in results:
                        if isinstance(res, BaseException):
                            raise res
                        processed += 1
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
        return processed
