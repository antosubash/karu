"""A finished job is not run again because the queue was away for a moment."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from karu._internal.json import SecretStr
from karu._internal.outage import is_unreachable
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.queue import (
    DatabaseDriver,
    JobEnvelope,
    MemoryDriver,
    QueueManager,
    Worker,
    create_queue_tables,
    job,
)
from karu.schema import Schema

RAN: list[str] = []


@job(name="outage.work", backoff=0)
async def work(fails: bool = False) -> None:
    RAN.append("ran")
    if fails:
        raise RuntimeError("broken")


class _AwayDriver(MemoryDriver):
    """A queue that can't be reached for the first ``away`` calls that settle a job."""

    def __init__(
        self,
        away: int,
        *,
        retry_after: float = 5.0,
        error: Exception | None = None,
        arrives: bool = False,
    ) -> None:
        super().__init__(retry_after=retry_after)
        self.away = away
        self.error = error or ConnectionError("the queue is away")
        self.arrives = arrives  # whether only the answer is lost

    async def _reach[T](self, call: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any) -> T:
        if self.away > 0:
            self.away -= 1
            if self.arrives:
                await call(*args, **kwargs)
            raise self.error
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


async def test_a_job_whose_answer_was_lost_still_continues_its_chain() -> None:
    driver = _AwayDriver(1, arrives=True)
    manager = _manager(driver)
    await manager.dispatch_chain([work(), work()])
    await Worker(manager, stop_when_empty=True).run()
    assert RAN == ["ran", "ran"]
    assert await driver.size() == 0


async def test_a_worker_stopped_after_a_lost_answer_still_continues_the_chain() -> None:
    driver = _AwayDriver(1, retry_after=60, arrives=True)
    manager = _manager(driver)
    await manager.dispatch_chain([work(), work()])
    worker = Worker(manager, shutdown_timeout=0.05)
    running = asyncio.create_task(worker.run())
    async with asyncio.timeout(5):
        while driver.away:
            await asyncio.sleep(0.01)
        worker.stop()
        await running
    await Worker(manager, stop_when_empty=True).run()
    assert RAN == ["ran", "ran"]


async def test_a_worker_stopped_while_a_report_is_on_its_way_continues_the_chain() -> None:
    reported = asyncio.Event()

    class _Silent(MemoryDriver):
        async def ack(self, receipt_id: str) -> bool:
            held = await super().ack(receipt_id)
            if not reported.is_set():
                reported.set()
                await asyncio.sleep(30)  # the report arrived, its answer never does
            return held

    manager = _manager(_Silent(retry_after=60))
    await manager.dispatch_chain([work(), work()])
    worker = Worker(manager, shutdown_timeout=0.05)
    running = asyncio.create_task(worker.run())
    async with asyncio.timeout(5):
        await reported.wait()
        worker.stop()
        await running
    await Worker(manager, stop_when_empty=True).run()
    assert RAN == ["ran", "ran"]


@pytest.mark.parametrize("fails", [False, True])
async def test_an_error_that_waiting_cannot_repair_does_not_hold_up_the_worker(
    fails: bool,
) -> None:
    driver = _AwayDriver(1, retry_after=60, error=ValueError("a value the store refuses"))
    manager = _manager(driver)
    await manager.dispatch(work(fails))
    async with asyncio.timeout(5):
        await Worker(manager, once=True).run()


async def test_a_worker_stopped_during_an_outage_settles_the_job_that_had_ended() -> None:
    driver = _AwayDriver(1000, retry_after=60)
    manager = _manager(driver)
    await manager.dispatch(work())
    worker = Worker(manager, shutdown_timeout=0.05)
    running = asyncio.create_task(worker.run())
    async with asyncio.timeout(5):
        while driver.away == 1000:
            await asyncio.sleep(0.01)
        worker.stop()
        driver.away = 0
        await running
    assert RAN == ["ran"]
    assert await driver.size() == 0
    assert await driver.pop(("default",)) is None


async def test_a_repeated_release_does_not_take_the_job_from_the_next_worker(db_url: str) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(db_url)))
    try:
        await create_queue_tables(Schema(db))
        driver = DatabaseDriver(db)
        await driver.push(JobEnvelope(id="1", job_name="outage.work", payload={}))
        first = await driver.pop(("default",))
        assert first is not None
        unused_try = JobEnvelope(id="1", job_name="outage.work", payload={}, attempts=0)
        assert await driver.release(first[0], unused_try) is True
        second = await driver.pop(("default",))
        assert second is not None
        assert second[1].attempts == first[1].attempts
        assert await driver.release(first[0], unused_try) is False
        assert await driver.renew(second[0]) is True
    finally:
        await db.close()


@pytest.mark.parametrize(
    ("url", "away"),
    [("postgresql://karu:karu@127.0.0.1:1/app", True), ("sqlite+aiosqlite:///:memory:", False)],
)
async def test_only_an_unreachable_database_counts_as_an_outage(url: str, away: bool) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(url)))
    try:
        with pytest.raises(Exception) as caught:
            await db.exec("SELECT * FROM missing")
        assert is_unreachable(caught.value) is away
    finally:
        await db.close()


@pytest.mark.parametrize("taken", [False, True])
async def test_a_job_settled_by_the_last_call_counts_as_done(
    taken: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = _AwayDriver(1, retry_after=0.1)  # too short for a second call
    manager = _manager(driver)
    await manager.dispatch(work())
    if taken:

        async def _not_held(receipt_id: str) -> bool:
            if driver.away == 0:
                return False
            driver.away -= 1
            raise driver.error

        monkeypatch.setattr(driver, "ack", _not_held)
    worker = Worker(manager, once=True)
    await worker.run()
    assert RAN == ["ran"]
    assert (worker.succeeded_count, worker.failed_count, worker.released_count) == (1, 0, 0)
