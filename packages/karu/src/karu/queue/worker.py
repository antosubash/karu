"""Bounded async queue Worker and shared envelope execution pipeline."""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

from karu._internal.protocols import NoOpTracer
from karu._internal.scope import _find_reporter, enter_unit, set_hidden_log_attrs
from karu.metrics.collectors import record_queue_job
from karu.queue._report import contained
from karu.queue._worker_exec import (
    SettleTracker,
    after_success,
    backoff_delay,
    contain_worker_crash,
    elapsed_ms,
    execute_job_body,
    fail_job,
    handle_deserialize_error,
    log_job_event,
    settle_cancelled_batch,
)
from karu.queue.contracts import (
    JobEnvelope,
    JobProcessed,
    JobProcessing,
    JobReleasedError,
    JobTimeoutError,
    UnknownJobError,
)
from karu.tracing.context import active_tracer, resolve_app_tracer

__all__ = ["SettleTracker", "Worker", "execute_envelope"]


def _record_queue_outcome(manager: Any, envelope: JobEnvelope, outcome: str) -> None:
    if outcome == "succeeded":
        record_queue_job(manager.app, envelope.queue, "processed")
    elif outcome == "failed":
        record_queue_job(manager.app, envelope.queue, "failed")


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
    tracker: SettleTracker | None = None,
    log_lifecycle: bool = False,
) -> Any:
    """Execute one dequeued JobEnvelope with UnitScope isolation, hooks, retries, and chains.

    ``log_lifecycle`` adds info-level ``queue.job.processing``/``queue.job.processed`` lines.
    """
    state = tracker if tracker is not None else SettleTracker()
    async with enter_unit(manager.app, clock=manager.clock) as unit:
        tracer = resolve_app_tracer(manager.app) if manager.app is not None else active_tracer()
        if isinstance(tracer, NoOpTracer):
            return await _execute_envelope_in_unit(
                manager,
                envelope,
                unit,
                state,
                driver=driver,
                receipt_id=receipt_id,
                connection=connection,
                rethrow=rethrow,
                executor=executor,
                on_outcome=on_outcome,
                log_lifecycle=log_lifecycle,
                span=None,
            )
        attrs = {
            "messaging.system": "karu",
            "messaging.destination.name": envelope.queue,
            "karu.job.name": envelope.job_name,
        }
        async with tracer.start_span("queue.process", attrs) as span:
            return await _execute_envelope_in_unit(
                manager,
                envelope,
                unit,
                state,
                driver=driver,
                receipt_id=receipt_id,
                connection=connection,
                rethrow=rethrow,
                executor=executor,
                on_outcome=on_outcome,
                log_lifecycle=log_lifecycle,
                span=span,
            )


async def _execute_envelope_in_unit(
    manager: Any,
    envelope: JobEnvelope,
    unit: Any,
    state: SettleTracker,
    *,
    driver: Any,
    receipt_id: str | None,
    connection: str,
    rethrow: bool,
    executor: ThreadPoolExecutor | None,
    on_outcome: Callable[[str], None] | None,
    log_lifecycle: bool,
    span: Any,
) -> Any:
    try:
        job_obj = manager.registry.deserialize(envelope.job_name, envelope.payload)
    except (UnknownJobError, TypeError, ValueError, KeyError) as exc:
        if span is not None:
            span.record_exception(exc)
        await handle_deserialize_error(
            manager, envelope, exc, driver=driver, receipt_id=receipt_id,
            connection=connection, rethrow=rethrow, tracker=state,
        )  # fmt: skip
        _record_queue_outcome(manager, envelope, "failed")
        if on_outcome is not None:
            on_outcome("failed")
        return None

    if await settle_cancelled_batch(manager, envelope, driver, receipt_id, connection, state):
        _record_queue_outcome(manager, envelope, "succeeded")
        if on_outcome is not None:
            on_outcome("succeeded")
        return None

    await manager.emit_event(JobProcessing(envelope=envelope, job=job_obj))
    if log_lifecycle:
        log_job_event(manager, "info", "queue.job.processing", envelope)
    t0 = time.perf_counter()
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
            # A release (rate limit, overlap) is not a failed attempt: give the try back.
            undo = replace(envelope, attempts=max(0, envelope.attempts - 1))
            await driver.release(receipt_id, undo, delay=rel.delay)
        else:
            await manager.release_unique_lock(envelope)
        state.settled = True
        log_job_event(
            manager, "debug", "queue.job.released", envelope,
            delay=rel.delay, duration_ms=elapsed_ms(t0),
        )  # fmt: skip
        await contained(
            manager, "event.job_processed", envelope,
            manager.emit_event, JobProcessed(envelope=envelope, job=job_obj, err=rel),
        )  # fmt: skip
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
        if span is not None:
            span.record_exception(err)
        if can_retry and envelope.attempts < envelope.max_tries:
            delay = backoff_delay(envelope)
            await driver.release(receipt_id, envelope, delay=delay)
            state.settled = True
            log_job_event(
                manager, "warning", "queue.job.retrying", envelope,
                delay=delay, error=f"{type(err).__name__}: {err}", duration_ms=elapsed_ms(t0),
            )  # fmt: skip
            outcome = "released"
        else:
            await fail_job(
                manager, envelope, err, driver=driver, receipt_id=receipt_id,
                connection=connection, tracker=state,
            )  # fmt: skip
            log_job_event(
                manager, "warning", "queue.job.failed", envelope,
                error=f"{type(err).__name__}: {err}", duration_ms=elapsed_ms(t0),
            )  # fmt: skip
            outcome = "failed"
        await contained(
            manager, "event.job_processed", envelope,
            manager.emit_event, JobProcessed(envelope=envelope, job=job_obj, err=err),
        )  # fmt: skip
        _record_queue_outcome(manager, envelope, outcome)
        if on_outcome is not None:
            on_outcome(outcome)
        if rethrow:
            raise err from exc
        return None

    await _drain_body_finishers()
    if driver is not None and receipt_id is not None:
        await driver.ack(receipt_id)
    state.settled = True
    if log_lifecycle:
        ms = elapsed_ms(t0)
        log_job_event(manager, "info", "queue.job.processed", envelope, duration_ms=ms)
    await after_success(manager, envelope, connection=connection, advance=True)
    await contained(
        manager, "event.job_processed", envelope,
        manager.emit_event, JobProcessed(envelope=envelope, job=job_obj, err=None),
    )  # fmt: skip
    _record_queue_outcome(manager, envelope, "succeeded")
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
        log_jobs: bool = True,
        shutdown_timeout: float | None = None,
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
        self._log_jobs = bool(log_jobs)
        if shutdown_timeout is None:
            self._shutdown_timeout: float | None = None
        else:
            timeout_val = float(shutdown_timeout)
            if not math.isfinite(timeout_val) or timeout_val < 0:
                raise ValueError("Worker shutdown_timeout must be a finite non-negative number.")
            self._shutdown_timeout = timeout_val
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
        tracker = SettleTracker()
        try:
            await execute_envelope(
                self._manager,
                envelope,
                driver=driver,
                receipt_id=receipt_id,
                connection=self._connection,
                rethrow=False,
                executor=executor,
                on_outcome=self._record_outcome,
                tracker=tracker,
                log_lifecycle=self._log_jobs,
            )
        except Exception as exc:
            outcome = await contain_worker_crash(
                self._manager, driver, receipt_id, envelope, exc,
                connection=self._connection, settled=tracker.settled,
            )  # fmt: skip
            _record_queue_outcome(self._manager, envelope, outcome)
            self._record_outcome(outcome)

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
                if limit is not None and claimed >= limit and not in_flight:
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
                done, in_flight = await _wait_in_flight_or_stop(in_flight, self._stop_event)
                processed += _collect_done(done)
        finally:
            try:
                processed += await _drain_in_flight(in_flight, self._shutdown_timeout)
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
        return processed


def _collect_done(done: set[asyncio.Task[None]]) -> int:
    """Retrieve exceptions from every completed task in ``done`` before raising the first."""
    first_exc: BaseException | None = None
    processed = 0
    for task in done:
        if task.cancelled():
            if first_exc is None:
                first_exc = asyncio.CancelledError()
            continue
        exc = task.exception()
        if exc is not None:
            if first_exc is None:
                first_exc = exc
            continue
        processed += 1
    if first_exc is not None:
        raise first_exc
    return processed


async def _wait_in_flight_or_stop(
    in_flight: set[asyncio.Task[None]],
    stop_event: asyncio.Event,
) -> tuple[set[asyncio.Task[None]], set[asyncio.Task[None]]]:
    """Wait until at least one in-flight task finishes or ``stop_event`` is set."""
    stop_task: asyncio.Task[bool] = asyncio.create_task(stop_event.wait())
    try:
        done, _pending = await asyncio.wait(
            {*in_flight, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        if not stop_task.done():
            stop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await stop_task
    done_jobs: set[asyncio.Task[None]] = {t for t in in_flight if t in done}
    remaining: set[asyncio.Task[None]] = in_flight - done_jobs
    return done_jobs, remaining


async def _drain_in_flight(
    in_flight: set[asyncio.Task[None]],
    shutdown_timeout: float | None,
) -> int:
    """Await in-flight worker tasks up to shutdown_timeout, cancelling stragglers."""
    if not in_flight:
        return 0
    timeout = None if shutdown_timeout is None else max(0.0, shutdown_timeout)
    try:
        done, pending = await asyncio.wait(in_flight, timeout=timeout)
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
    except BaseException:
        for task in in_flight:
            if not task.done():
                task.cancel()
        await asyncio.gather(*in_flight, return_exceptions=True)
        raise
    return _collect_done(done)
