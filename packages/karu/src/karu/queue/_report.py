"""Contain and report queue bookkeeping errors without killing the worker."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from typing import Any

from karu._internal.outage import is_unreachable
from karu._internal.scope import _find_reporter
from karu.queue.contracts import JobEnvelope

__all__ = ["contained", "log_job_event", "report_end", "report_queue_error"]

_FIRST_REPORT_DELAY = 0.1
_MAX_REPORT_DELAY = 2.0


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


async def report_end(
    manager: Any,
    envelope: JobEnvelope,
    call: Callable[..., Awaitable[Any]],
    *args: Any,
    held_until: float,
    wait_until: float,
    unanswered: list[BaseException],
    **kwargs: Any,
) -> bool:
    """Tell the driver how a job ended, and return whether its worker still held the job.

    Giving up would run a finished job again, so an outage is waited out until the reservation
    lapses (``held_until``, in ``time.monotonic()``). From then on another worker may have the job.
    A stopping worker waits only until ``wait_until``. ``unanswered`` collects the calls that may
    have arrived although no answer did, also for when this is called again after an interruption.
    """
    delay = _FIRST_REPORT_DELAY
    while True:
        try:
            held = bool(await call(*args, **kwargs))
        except asyncio.CancelledError as exc:
            unanswered.append(exc)
            raise
        except Exception as exc:
            if not is_unreachable(exc):
                raise
            unanswered.append(exc)
            if time.monotonic() + delay >= wait_until:
                raise
            if len(unanswered) == 1:
                log_job_event(
                    manager, "warning", "queue.job.settle_retrying", envelope, error=str(exc)
                )
        else:
            # While no other worker can have the job, an earlier call arrived without an answer.
            return held or (bool(unanswered) and time.monotonic() < held_until)
        await asyncio.sleep(delay)
        delay = min(delay * 2, _MAX_REPORT_DELAY)
