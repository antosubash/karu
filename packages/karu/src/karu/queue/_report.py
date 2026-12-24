"""Contain and report queue bookkeeping errors without killing the worker."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

from karu._internal.scope import _find_reporter
from karu.queue.contracts import JobEnvelope

__all__ = ["contained", "log_job_event", "report_queue_error"]


def log_job_event(
    manager: Any, level: str, event: str, envelope: JobEnvelope, **fields: Any
) -> None:
    """Emit a structured queue job event on app.logger when configured."""
    log_fn = getattr(getattr(manager.app, "logger", None), level, None)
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


async def report_queue_error(manager: Any, event: str, exc: BaseException, **fields: Any) -> None:
    """Report ``exc`` through the App's error reporter (which logs it), never raising."""
    app = manager.app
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
    envelope: JobEnvelope,
    fn: Callable[..., Awaitable[Any]],
    *args: Any,
    _retries: int = 1,
    **kwargs: Any,
) -> Any:
    """Run one post-processing step; retry transient errors, then report and return None.

    Bookkeeping that runs after a job is settled (ack/fail) must never kill the worker;
    failures are reported via the App's reporter.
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
                job=envelope.job_name,
                job_id=envelope.id,
            )
    return None
