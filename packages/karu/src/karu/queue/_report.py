"""Contain and report queue bookkeeping errors without killing the worker."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

from karu._internal.scope import _find_reporter

__all__ = ["contained", "drain_in_flight", "report_queue_error", "wait_in_flight_or_stop"]


async def report_queue_error(manager: Any, event: str, exc: BaseException, **fields: Any) -> None:
    """Report ``exc`` through the App's error reporter (which logs it), never raising."""
    app = getattr(manager, "app", None)
    reporter = _find_reporter(app) if app is not None else None
    if reporter is not None:
        with contextlib.suppress(Exception):
            await reporter.report(exc, phase=event, **fields)
        return
    logger = getattr(app, "logger", None)
    log_fn = getattr(logger, "error", None)
    if callable(log_fn):
        with contextlib.suppress(Exception):
            log_fn(event, error_type=type(exc).__name__, error=str(exc), **fields)


async def contained(
    manager: Any,
    step: str,
    envelope: Any,
    fn: Callable[..., Awaitable[Any]],
    *args: Any,
    _retries: int = 1,
    **kwargs: Any,
) -> Any:
    """Run one post-processing step; retry transient errors, then report and return None.

    Bookkeeping that runs after a job is settled (ack/fail) must never kill the worker
    (Laravel catches Throwable per job); failures are reported via the App's reporter.
    """
    attempts = max(1, int(_retries))
    for attempt in range(attempts):
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:
            if attempt + 1 < attempts:
                await asyncio.sleep(0.05 * (2**attempt))
                continue
            await report_queue_error(
                manager,
                "queue.job.bookkeeping_failed",
                exc,
                step=step,
                job=getattr(envelope, "job_name", None),
                job_id=getattr(envelope, "id", None),
            )
    return None


async def wait_in_flight_or_stop(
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


async def drain_in_flight(
    in_flight: set[asyncio.Task[None]],
    shutdown_timeout: float | None,
) -> int:
    """Await in-flight worker tasks up to shutdown_timeout, cancelling stragglers."""
    if not in_flight:
        return 0
    if shutdown_timeout is None:
        results = await asyncio.gather(*in_flight, return_exceptions=True)
        for res in results:
            if isinstance(res, BaseException):
                raise res
        return len(results)
    done, pending = await asyncio.wait(in_flight, timeout=max(0.0, shutdown_timeout))
    if pending:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    processed = 0
    for task in done:
        if task.cancelled():
            raise asyncio.CancelledError
        exc = task.exception()
        if exc is not None:
            raise exc
        processed += 1
    return processed
