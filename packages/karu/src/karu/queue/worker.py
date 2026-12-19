"""Bounded async queue Worker and shared envelope execution pipeline."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from typing import Any

from karu._internal.scope import enter_unit, set_hidden_log_attrs
from karu.queue.contracts import (
    Failer,
    JobEnvelope,
    JobFailed,
    JobProcessed,
    JobProcessing,
    JobReleasedError,
    JobTimeoutError,
    UnknownJobError,
    now_ts,
)

__all__ = ["Worker", "execute_envelope"]


def _backoff_delay(envelope: JobEnvelope) -> float:
    if not envelope.backoff:
        return 0.0
    idx = min(max(0, envelope.attempts - 1), len(envelope.backoff) - 1)
    return max(0.0, float(envelope.backoff[idx]))


async def _run_middleware(
    middleware: Sequence[Any],
    job_obj: Any,
    envelope: JobEnvelope,
    handler: Callable[[], Awaitable[Any]],
) -> Any:
    async def _call_at(index: int) -> Any:
        if index >= len(middleware):
            return await handler()
        mw = middleware[index]
        return await mw.handle(job_obj, envelope, lambda: _call_at(index + 1))

    return await _call_at(0)


async def _advance_chain(manager: Any, envelope: JobEnvelope, *, connection: str | None) -> None:
    if not envelope.chain:
        return
    next_raw = dict(envelope.chain[0])
    next_raw.pop("_chain_id", None)
    rest = envelope.chain[1:]
    next_env = JobEnvelope.from_dict(next_raw)
    next_env = replace(next_env, chain=rest, available_at=now_ts(manager.clock))
    await manager.push_raw_envelope(next_env, connection=connection)


async def _fail_job(
    manager: Any,
    envelope: JobEnvelope,
    exc: BaseException,
    *,
    driver: Any,
    receipt_id: str | None,
    connection: str,
) -> None:
    await manager.release_unique_lock(envelope)
    if driver is not None and receipt_id is not None:
        if isinstance(driver, Failer):
            await driver.fail(receipt_id, envelope, exc, connection=connection)
        else:
            await driver.ack(receipt_id)
    if envelope.batch_id is not None:
        await manager.batches.record_failure(envelope.batch_id, envelope.id)
    if envelope.chain:
        await manager.handle_chain_failure(envelope, exc)
    await manager.emit_event(JobFailed(envelope=envelope, err=exc))


async def _execute_job_body(manager: Any, job_obj: Any, envelope: JobEnvelope) -> Any:
    raw_mw = getattr(job_obj, "middleware", ())
    middleware = tuple(raw_mw) if isinstance(raw_mw, (list, tuple)) else ()

    async def _invoke() -> Any:
        result = job_obj.handle()
        if inspect.isawaitable(result):
            return await result
        return result

    async with asyncio.timeout(envelope.timeout):
        return await _run_middleware(middleware, job_obj, envelope, _invoke)


async def execute_envelope(
    manager: Any,
    envelope: JobEnvelope,
    *,
    driver: Any = None,
    receipt_id: str | None = None,
    connection: str = "default",
    rethrow: bool = False,
) -> Any:
    """Execute one dequeued JobEnvelope with UnitScope isolation, hooks, retries, and chains."""
    try:
        job_obj = manager.registry.deserialize(envelope.job_name, envelope.payload)
    except UnknownJobError as exc:
        await _fail_job(
            manager, envelope, exc, driver=driver, receipt_id=receipt_id, connection=connection
        )
        if rethrow:
            raise
        return None

    if envelope.batch_id is not None:
        batch = await manager.batches.find(envelope.batch_id)
        if batch is not None and batch.cancelled():
            if driver is not None and receipt_id is not None:
                await driver.ack(receipt_id)
            await manager.release_unique_lock(envelope)
            return None

    await manager.emit_event(JobProcessing(envelope=envelope, job=job_obj))

    try:
        async with enter_unit(manager.app, clock=manager.clock):
            token = set_hidden_log_attrs(envelope.hidden_log_attrs)
            try:
                result = await _execute_job_body(manager, job_obj, envelope)
            finally:
                set_hidden_log_attrs(())
                del token
    except JobReleasedError as rel:
        if driver is not None and receipt_id is not None:
            await driver.release(receipt_id, envelope, delay=rel.delay)
        await manager.emit_event(JobProcessed(envelope=envelope, job=job_obj, err=rel))
        return None
    except BaseException as exc:
        if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
            raise
        err: BaseException = (
            JobTimeoutError(f"Job {envelope.job_name!r} timed out after {envelope.timeout}s.")
            if isinstance(exc, TimeoutError)
            else exc
        )
        if envelope.attempts < envelope.max_tries and driver is not None and receipt_id is not None:
            delay = _backoff_delay(envelope)
            await driver.release(receipt_id, envelope, delay=delay)
            await manager.emit_event(JobProcessed(envelope=envelope, job=job_obj, err=err))
            if rethrow:
                raise err from exc
            return None
        await _fail_job(
            manager, envelope, err, driver=driver, receipt_id=receipt_id, connection=connection
        )
        await manager.emit_event(JobProcessed(envelope=envelope, job=job_obj, err=err))
        if rethrow:
            raise err from exc
        return None

    if driver is not None and receipt_id is not None:
        await driver.ack(receipt_id)
    await manager.release_unique_lock(envelope)
    await _advance_chain(manager, envelope, connection=connection)
    if envelope.batch_id is not None:
        await manager.batches.record_success(envelope.batch_id)
    await manager.emit_event(JobProcessed(envelope=envelope, job=job_obj, err=None))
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
        self._min_sleep = max(0.001, float(min_sleep))
        self._max_sleep = max(self._min_sleep, float(max_sleep))
        self._stop_event = stop_event if stop_event is not None else asyncio.Event()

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

    async def _run_one(self, driver: Any, receipt_id: str, envelope: JobEnvelope) -> None:
        await execute_envelope(
            self._manager,
            envelope,
            driver=driver,
            receipt_id=receipt_id,
            connection=self._connection,
            rethrow=False,
        )

    async def run(self) -> int:
        driver = self._manager.use(self._connection)
        processed = 0
        claimed = 0
        sleep_delay = self._min_sleep
        in_flight: set[asyncio.Task[None]] = set()
        limit = 1 if self._once else self._max_jobs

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
                    task = asyncio.create_task(self._run_one(driver, receipt_id, envelope))
                    in_flight.add(task)

                if not in_flight:
                    if self._once:
                        break
                    await self._sleep_or_stop(sleep_delay)
                    sleep_delay = min(self._max_sleep, sleep_delay * 2.0)
                    continue

                done, in_flight = await asyncio.wait(in_flight, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    await task
                    processed += 1
        finally:
            if in_flight:
                results = await asyncio.gather(*in_flight, return_exceptions=True)
                for res in results:
                    if isinstance(res, BaseException):
                        raise res
                    processed += 1

        return processed
