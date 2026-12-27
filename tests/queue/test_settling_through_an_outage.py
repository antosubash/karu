"""A finished job is not run again because the queue was away for a moment."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from karu.queue import JobEnvelope, MemoryDriver, QueueManager, Worker, job

RAN: list[str] = []


@job(name="outage.work", backoff=0)
async def work(fails: bool = False) -> None:
    RAN.append("ran")
    if fails:
        raise RuntimeError("broken")


class _AwayDriver(MemoryDriver):
    """A queue that can't be reached for the first ``away`` calls that settle a job."""

    def __init__(self, away: int, *, retry_after: float = 5.0) -> None:
        super().__init__(retry_after=retry_after)
        self.away = away

    async def _reach[T](self, call: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any) -> T:
        if self.away > 0:
            self.away -= 1
            raise ConnectionError("the queue is away")
        return await call(*args, **kwargs)

    async def ack(self, receipt_id: str) -> bool:
        return await self._reach(super().ack, receipt_id)

    async def release(self, receipt_id: str, envelope: JobEnvelope, delay: float = 0.0) -> bool:
        return await self._reach(super().release, receipt_id, envelope, delay)

    async def fail(
        self,
        receipt_id: str,
        envelope: JobEnvelope,
        exc: BaseException,
        *,
        connection: str = "memory",
    ) -> str:
        return await self._reach(super().fail, receipt_id, envelope, exc, connection=connection)


def _manager(driver: MemoryDriver) -> QueueManager:
    RAN.clear()
    manager = QueueManager(drivers={"memory": driver}, default="memory")
    manager.register_job(work)
    return manager


@pytest.mark.parametrize(("fails", "runs", "failed"), [(False, 1, 0), (True, 3, 1)])
async def test_a_job_is_settled_when_the_queue_is_back(fails: bool, runs: int, failed: int) -> None:
    driver = _AwayDriver(2)
    manager = _manager(driver)
    await manager.dispatch(work(fails))
    worker = Worker(manager, stop_when_empty=True)
    await worker.run()
    assert len(RAN) == runs
    assert worker.failed_count == failed
    assert len(await driver.failed_jobs()) == failed
    assert await driver.size() == 0


async def test_a_job_that_never_settles_is_not_counted_as_failed() -> None:
    driver = _AwayDriver(1000, retry_after=0.4)
    manager = _manager(driver)
    await manager.dispatch(work())
    worker = Worker(manager, once=True)
    started = time.monotonic()
    await worker.run()
    assert time.monotonic() - started < 3  # not longer than the reservation, and not twice
    assert (worker.succeeded_count, worker.failed_count, worker.released_count) == (0, 0, 1)

    driver.away = 0
    await asyncio.sleep(0.5)
    await Worker(manager, once=True).run()
    assert RAN == ["ran", "ran"]


async def test_a_stopping_worker_does_not_wait_for_the_queue() -> None:
    driver = _AwayDriver(1000, retry_after=60)
    manager = _manager(driver)

    @job(name="outage.slow")
    async def slow() -> None:
        worker.stop()
        await asyncio.sleep(30)

    manager.register_job(slow)
    await manager.dispatch(slow())
    worker = Worker(manager, shutdown_timeout=0.05)
    async with asyncio.timeout(5):
        await worker.run()
