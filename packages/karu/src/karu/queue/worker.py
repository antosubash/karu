"""Bounded async queue Worker and the entry point for running one envelope."""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
from collections.abc import Sequence
from typing import Any

from karu._internal.signals import clear_cancellation
from karu.queue._job_run import JobRun
from karu.queue._report import report_queue_error
from karu.queue.contracts import JobEnvelope

__all__ = ["Worker", "execute_envelope"]

_MIN_ERROR_DELAY = 1.0
_MAX_ERROR_DELAY = 30.0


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
    run = JobRun(manager, envelope, driver, receipt_id, connection)
    try:
        return await run.execute(rethrow=rethrow)
    except Exception as exc:
        if not run.settled:  # an error outside the job's body
            await run.recover_from_crash(exc)
        raise


class Worker:
    """Bounded concurrent queue worker with adaptive polling backoff and graceful drain."""

    def __init__(
        self,
        manager: Any,
        *,
        queues: Sequence[str] | None = None,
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
        self._queues = (manager.default_queue,) if queues is None else tuple(queues)
        self._connection = connection if connection is not None else manager.default_connection
        self._concurrency = int(concurrency)
        self._max_jobs = max_jobs
        self._once = bool(once)
        self._stop_when_empty = bool(stop_when_empty)
        self._min_sleep = max(0.001, float(min_sleep))
        self._max_sleep = max(self._min_sleep, float(max_sleep))
        self._stop_event = stop_event if stop_event is not None else asyncio.Event()
        self._log_jobs = bool(log_jobs)
        self._interrupting = False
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

    @property
    def stop_event(self) -> asyncio.Event:
        return self._stop_event

    def stop(self) -> None:
        self._stop_event.set()

    async def _run_one(
        self, driver: Any, receipt_id: str, envelope: JobEnvelope, popped_at: float
    ) -> None:
        run = JobRun(
            self._manager, envelope, driver, receipt_id, self._connection, self._log_jobs, popped_at
        )
        try:
            await run.execute()
        except asyncio.CancelledError as exc:
            if self._interrupting:
                await run.give_back_interrupted()
                raise
            # The job cancelled its own task, which must not stop the worker.
            clear_cancellation()
            await run.recover_from_crash(exc)
        except Exception as exc:
            await run.recover_from_crash(exc)
        if run.outcome == "failed":
            self.failed_count += 1
        elif run.outcome == "released":
            self.released_count += 1
        else:
            self.succeeded_count += 1

    async def run(self) -> int:
        driver = self._manager.use(self._connection)
        self.succeeded_count, self.failed_count, self.released_count = 0, 0, 0
        self._interrupting = False
        claimed = 0
        one_shot = self._once or self._stop_when_empty
        polled = False
        delay = self._min_sleep
        in_flight: set[asyncio.Task[None]] = set()
        limit = 1 if self._once else self._max_jobs

        def _wants_more() -> bool:
            return len(in_flight) < self._concurrency and (limit is None or claimed < limit)

        try:
            while not self._stop_event.is_set():
                max_delay = self._max_sleep
                while _wants_more() and not self._stop_event.is_set():
                    popped_at = time.monotonic()
                    try:
                        popped = await driver.pop(self._queues)
                    except Exception as exc:
                        if one_shot or not polled:
                            raise  # a wrong setting, more likely than an outage
                        await report_queue_error(
                            self._manager, "queue.worker.poll_failed", exc,
                            connection=self._connection,
                        )  # fmt: skip
                        delay, max_delay = max(delay, _MIN_ERROR_DELAY), _MAX_ERROR_DELAY
                        break
                    polled = True
                    delay = min(delay, self._max_sleep)
                    if popped is None:
                        break
                    claimed += 1
                    delay = self._min_sleep
                    in_flight.add(asyncio.create_task(self._run_one(driver, *popped, popped_at)))
                if not in_flight and (one_shot or not _wants_more()):
                    break
                # With a free slot, look for new jobs again even while others are running.
                timeout = delay if _wants_more() else None
                done, in_flight = await _wait_in_flight_or_stop(
                    in_flight, self._stop_event, timeout
                )
                _raise_first_error(done)
                if not done:
                    delay = min(max_delay, delay * 2.0)
        finally:
            await self._drain(in_flight)
        return self.succeeded_count + self.failed_count + self.released_count

    async def _drain(self, in_flight: set[asyncio.Task[None]]) -> None:
        """Wait up to ``shutdown_timeout`` for the running jobs, then cancel the rest."""
        if not in_flight:
            return
        try:
            done, _ = await asyncio.wait(in_flight, timeout=self._shutdown_timeout)
        finally:
            self._interrupting = True
            for task in in_flight:
                task.cancel()
            await asyncio.gather(*in_flight, return_exceptions=True)
        _raise_first_error(done)


def _raise_first_error(done: set[asyncio.Task[None]]) -> None:
    """Raise the first error in ``done``, after retrieving them all."""
    errors = [asyncio.CancelledError() if t.cancelled() else t.exception() for t in done]
    for error in errors:
        if error is not None:
            raise error


async def _wait_in_flight_or_stop(
    in_flight: set[asyncio.Task[None]],
    stop_event: asyncio.Event,
    timeout: float | None,
) -> tuple[set[asyncio.Task[None]], set[asyncio.Task[None]]]:
    """Wait until an in-flight task finishes, ``stop_event`` is set, or ``timeout`` passes."""
    stop_task: asyncio.Task[bool] = asyncio.create_task(stop_event.wait())
    try:
        done, _pending = await asyncio.wait(
            {*in_flight, stop_task},
            timeout=timeout,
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
