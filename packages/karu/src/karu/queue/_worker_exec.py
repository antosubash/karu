"""Internal helpers for Worker envelope execution, sync thread offload, and chain advancement."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import inspect
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

from karu.queue.contracts import (
    Failer,
    JobEnvelope,
    JobFailed,
    JobProcessed,
    now_ts,
)
from karu.queue.job import FunctionJob

__all__ = [
    "advance_chain",
    "backoff_delay",
    "execute_job_body",
    "fail_job",
    "handle_deserialize_error",
    "log_job_event",
    "run_middleware",
]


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
        manager.clear_chain_catch(envelope.chain_id)
        return
    next_raw = dict(envelope.chain[0])
    raw_cid = next_raw.pop("_chain_id", None)
    chain_id = envelope.chain_id or (raw_cid if isinstance(raw_cid, str) else None)
    next_env = JobEnvelope.from_dict(next_raw)
    next_env = replace(
        next_env,
        chain=envelope.chain[1:],
        chain_id=chain_id,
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


async def fail_job(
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
    if envelope.chain or envelope.chain_id is not None:
        await manager.handle_chain_failure(envelope, exc)
    await manager.emit_event(JobFailed(envelope=envelope, err=exc))


async def execute_job_body(
    job_obj: Any, envelope: JobEnvelope, *, executor: ThreadPoolExecutor | None = None
) -> Any:
    raw_mw = getattr(job_obj, "middleware", ())
    middleware = tuple(raw_mw) if isinstance(raw_mw, (list, tuple)) else ()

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
    rethrow: bool,
) -> None:
    await fail_job(
        manager, envelope, exc, driver=driver, receipt_id=receipt_id, connection=connection
    )
    await manager.emit_event(JobProcessed(envelope=envelope, job=None, err=exc))
    if rethrow:
        raise exc
