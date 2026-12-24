"""Internal helpers for Worker envelope execution, sync thread offload, and chain advancement."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import inspect
import time
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

from karu.queue._debounce import claim_debounced
from karu.queue._report import contained, report_queue_error
from karu.queue.contracts import (
    Failer,
    JobEnvelope,
    JobFailed,
    JobProcessed,
    now_ts,
)
from karu.queue.job import FunctionJob, job_middleware_of

__all__ = [
    "SettleTracker",
    "advance_chain",
    "after_success",
    "backoff_delay",
    "contain_worker_crash",
    "elapsed_ms",
    "execute_job_body",
    "fail_job",
    "handle_deserialize_error",
    "log_job_event",
    "run_middleware",
    "settle_cancelled_batch",
    "settle_debounced",
]


class SettleTracker:
    """Records whether a reserved job was handed back to the driver (ack/release/fail)."""

    __slots__ = ("settled",)

    def __init__(self) -> None:
        self.settled = False


def log_job_event(
    manager: Any, level: str, event: str, envelope: JobEnvelope, **fields: Any
) -> None:
    """Emit a structured queue job event on app.logger when configured."""
    app_logger = getattr(getattr(manager, "app", None), "logger", None)
    if app_logger is None:
        return
    log_fn = getattr(app_logger, level, None)
    if not callable(log_fn):
        return
    with contextlib.suppress(Exception):
        log_fn(
            event,
            job=envelope.job_name,
            job_id=envelope.id,
            queue=envelope.queue,
            attempt=envelope.attempts,
            max_tries=envelope.max_tries,
            **fields,
        )


def elapsed_ms(t0: float) -> float:
    """Milliseconds since ``time.perf_counter()`` value ``t0``, rounded for logs."""
    return round((time.perf_counter() - t0) * 1000.0, 2)


def backoff_delay(envelope: JobEnvelope) -> float:
    if not envelope.backoff:
        return 0.0
    idx = min(max(0, envelope.attempts - 1), len(envelope.backoff) - 1)
    return max(0.0, float(envelope.backoff[idx]))


async def run_middleware(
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


async def _run_sync_in_executor(fn: Callable[[], Any], executor: ThreadPoolExecutor | None) -> Any:
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    return await loop.run_in_executor(executor, ctx.run, fn)


async def advance_chain(manager: Any, envelope: JobEnvelope, *, connection: str | None) -> None:
    if not envelope.chain:
        return
    next_raw = dict(envelope.chain[0])
    raw_cid = next_raw.pop("_chain_id", None)
    chain_id = envelope.chain_id or (raw_cid if isinstance(raw_cid, str) else None)
    next_env = JobEnvelope.from_dict(next_raw)
    next_env = replace(
        next_env,
        chain=envelope.chain[1:],
        chain_id=chain_id,
        chain_catch=envelope.chain_catch,
        unique_owner=None,
        available_at=now_ts(manager.clock),
    )
    acquired_env: JobEnvelope | None = None
    drv = manager.use(connection)
    if next_env.unique_key is not None:
        acquired = await manager._acquire_unique(
            next_env, manager.unique_for_envelope(next_env), driver=drv
        )
        if acquired is None:
            return
        next_env = acquired
        acquired_env = acquired
    try:
        await manager.push_raw_envelope(next_env, connection=connection)
    except BaseException:
        if acquired_env is not None:
            await manager.release_unique_lock(acquired_env)
        raise


async def settle_cancelled_batch(
    manager: Any, envelope: JobEnvelope, driver: Any, receipt_id: str | None,
    connection: str, tracker: Any,
) -> bool:  # fmt: skip
    """Ack (without running) a job whose batch was cancelled; True when it was settled."""
    if envelope.batch_id is None:
        return False
    batch = await manager.batches.find(envelope.batch_id)
    if batch is None or not batch.cancelled():
        return False
    if driver is not None and receipt_id is not None:
        await driver.ack(receipt_id)
    tracker.settled = True
    await after_success(manager, envelope, connection=connection, advance=False)
    return True


async def settle_debounced(
    manager: Any, envelope: JobEnvelope, driver: Any, receipt_id: str | None, tracker: Any
) -> bool:
    """Ack (without running) a job that a newer dispatch replaced; True when it was settled."""
    if envelope.debounce_key is None:
        return False
    try:
        if await claim_debounced(manager, envelope):
            return False
    except Exception as exc:
        # An unreachable cache must not use up the job's tries: better one extra run.
        log_job_event(manager, "warning", "queue.job.debounce_failed", envelope, error=str(exc))
        return False
    if driver is not None and receipt_id is not None:
        await driver.ack(receipt_id)
    tracker.settled = True
    log_job_event(manager, "debug", "queue.job.debounced", envelope)
    return True


async def fail_job(
    manager: Any,
    envelope: JobEnvelope,
    exc: BaseException,
    *,
    driver: Any,
    receipt_id: str | None,
    connection: str,
    tracker: Any = None,
) -> None:
    """Settle a permanently failed job, then run contained (never fatal) bookkeeping."""
    if driver is not None and receipt_id is not None:
        if isinstance(driver, Failer):
            await driver.fail(receipt_id, envelope, exc, connection=connection)
        else:
            await driver.ack(receipt_id)
    if tracker is not None:
        tracker.settled = True
    await contained(manager, "release_unique", envelope, manager.release_unique_lock, envelope)
    if envelope.batch_id is not None:
        outcome = await contained(
            manager, "batch.record_failure", envelope,
            manager.batches.record_failure, envelope.batch_id, envelope.id, _retries=3,
        )  # fmt: skip
        await contained(
            manager, "batch.callbacks", envelope, manager.settle_batch, outcome, error=exc
        )
    if envelope.chain_catch:
        await contained(
            manager, "chain.catch", envelope,
            manager.handle_chain_failure, envelope, exc, connection=connection,
        )  # fmt: skip
    await contained(
        manager, "event.job_failed", envelope,
        manager.emit_event, JobFailed(envelope=envelope, err=exc),
    )  # fmt: skip


async def execute_job_body(
    job_obj: Any, envelope: JobEnvelope, *, executor: ThreadPoolExecutor | None = None
) -> Any:
    middleware = job_middleware_of(job_obj)

    async def _invoke() -> Any:
        if isinstance(job_obj, FunctionJob) and not inspect.iscoroutinefunction(job_obj.fn):
            fn = functools.partial(job_obj.fn, **job_obj.kwargs)
            result = await _run_sync_in_executor(fn, executor)
        elif not inspect.iscoroutinefunction(job_obj.handle):
            result = await _run_sync_in_executor(job_obj.handle, executor)
        else:
            result = job_obj.handle()
        if inspect.isawaitable(result):
            return await result
        return result

    async with asyncio.timeout(envelope.timeout):
        return await run_middleware(middleware, job_obj, envelope, _invoke)


async def handle_deserialize_error(
    manager: Any,
    envelope: JobEnvelope,
    exc: BaseException,
    *,
    driver: Any,
    receipt_id: str | None,
    connection: str,
    tracker: Any = None,
) -> None:
    await fail_job(
        manager, envelope, exc, driver=driver, receipt_id=receipt_id,
        connection=connection, tracker=tracker,
    )  # fmt: skip
    await contained(
        manager, "event.job_processed", envelope,
        manager.emit_event, JobProcessed(envelope=envelope, job=None, err=exc),
    )  # fmt: skip


async def after_success(
    manager: Any, envelope: JobEnvelope, *, connection: str, advance: bool
) -> None:
    """Contained post-ack bookkeeping: unique lock, chain advance, batch counters/callbacks."""
    await contained(manager, "release_unique", envelope, manager.release_unique_lock, envelope)
    if advance:
        await contained(
            manager, "chain.advance", envelope, advance_chain, manager, envelope,
            connection=connection, _retries=3,
        )  # fmt: skip
    if envelope.batch_id is not None:
        outcome = await contained(
            manager, "batch.record_success", envelope,
            manager.batches.record_success, envelope.batch_id, _retries=3,
        )  # fmt: skip
        await contained(manager, "batch.callbacks", envelope, manager.settle_batch, outcome)


async def contain_worker_crash(
    manager: Any,
    driver: Any,
    receipt_id: str,
    envelope: JobEnvelope,
    exc: Exception,
    *,
    connection: str,
    settled: bool,
) -> str:
    """Keep the worker alive when per-job processing raises outside the job body.

    Reports the error; an unsettled job is released for retry (or failed once its
    tries are exhausted). Returns the outcome label for the worker's counters.
    """
    await report_queue_error(
        manager, "queue.worker.job_crashed", exc,
        job=envelope.job_name, job_id=envelope.id, connection=connection,
    )  # fmt: skip
    if settled:
        return "failed"
    if envelope.attempts < envelope.max_tries:
        await contained(
            manager, "release_after_crash", envelope,
            driver.release, receipt_id, envelope, delay=backoff_delay(envelope),
        )  # fmt: skip
        return "released"
    await contained(
        manager, "fail_after_crash", envelope, fail_job, manager, envelope, exc,
        driver=driver, receipt_id=receipt_id, connection=connection,
    )  # fmt: skip
    return "failed"
