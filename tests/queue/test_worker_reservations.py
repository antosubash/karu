"""Reservations, tries and polling of the queue worker, on every driver that reserves jobs."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from karu._internal.json import SecretStr
from karu.cache import CacheManager, MemoryStore
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.queue import (
    DatabaseDriver,
    JobEnvelope,
    JobTimeoutError,
    MemoryDriver,
    QueueError,
    QueueManager,
    RedisDriver,
    Renewer,
    Worker,
    create_queue_tables,
    execute_envelope,
    job,
)
from karu.queue.contracts import UNREADABLE_JOB
from karu.redis import Connections
from karu.schema import Schema
from karu.testing.services import require_redis

events: list[str] = []
gate = threading.Event()


@pytest.fixture(autouse=True)
def _clear() -> None:
    events.clear()
    gate.clear()


@job(tries=2, backoff=0.0)
@dataclass
class Work:
    name: str
    seconds: float = 0.0
    fail: bool = False

    async def handle(self) -> None:
        events.append(self.name)
        await asyncio.sleep(self.seconds)
        if self.fail:
            raise RuntimeError("boom")


@job(tries=1)
@dataclass
class SelfCancelling:
    async def handle(self) -> None:
        raise asyncio.CancelledError


@job(tries=1)
@dataclass
class OwnTimeout:
    async def handle(self) -> None:
        raise TimeoutError("socket timed out")


@job(tries=1, timeout=0.05)
def stuck() -> None:
    gate.wait(5.0)


@job
def quick() -> None:
    events.append("quick")


@job(unique=True)
@dataclass
class UniqueWork(Work):
    def unique_id(self) -> str:
        return "same"


JOBS = (Work, SelfCancelling, OwnTimeout, stuck, quick, UniqueWork)


@asynccontextmanager
async def redis_driver(url: str, **options: Any) -> AsyncGenerator[RedisDriver]:
    connections = Connections({"default": url})
    driver = RedisDriver(connections.from_(), prefix=f"karu_test:{uuid.uuid4().hex}:", **options)
    try:
        yield driver
    finally:
        if keys := await driver.scan_keys():
            await driver.client.delete(*keys)
        await connections.close()


def manager(driver: Any, **options: Any) -> QueueManager:
    mgr = QueueManager(drivers={"main": driver}, default="main", **options)
    for each in JOBS:
        mgr.register_job(each)
    return mgr


@pytest.fixture(params=["memory", "sqlite", "postgres", "redis"])
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[str, str]:
    """The kind of driver and its URL."""
    if request.param == "postgres":
        return request.param, request.getfixturevalue("pg_schema_url")
    if request.param == "redis":
        return request.param, require_redis()
    return request.param, f"sqlite+aiosqlite:///{tmp_path / 'queue.db'}"


@pytest.fixture
async def driver(backend: tuple[str, str]) -> AsyncIterator[Any]:
    """A driver whose reservations lapse after 0.3 seconds."""
    kind, url = backend
    if kind == "memory":
        yield MemoryDriver(retry_after=0.3)
        return
    if kind == "redis":
        async with redis_driver(url, retry_after=0.3) as redis:
            yield redis
        return
    db = open_db(DatabaseConfig(url=SecretStr(url)))
    try:
        await create_queue_tables(Schema(db))
        yield DatabaseDriver(db, retry_after=0.3)
    finally:
        await db.close()


async def test_a_long_job_keeps_its_reservation(driver: Any) -> None:
    assert isinstance(driver, Renewer)
    driver._retry_after = 1.0  # so that a busy machine still renews it in time
    mgr = manager(driver)
    await mgr.dispatch(Work("long", seconds=2.0))
    first = asyncio.create_task(Worker(mgr, once=True).run())
    await asyncio.sleep(1.4)
    assert await Worker(mgr, once=True).run() == 0
    assert await first == 1
    assert events == ["long"]
    assert await driver.pop(["default"]) is None


async def test_a_lapsed_reservation_cannot_settle_the_job(driver: Any) -> None:
    mgr = manager(driver)
    await mgr.dispatch(Work("slow"))
    old, envelope = await driver.pop(["default"])
    await asyncio.sleep(0.35)
    new, again = await driver.pop(["default"])
    assert again.attempts == 2

    assert await driver.renew(old) is False
    assert await driver.ack(old) is False
    assert await driver.fail(old, envelope, RuntimeError("late")) == ""
    assert await driver.release(old, envelope) is False
    assert await driver.failed_jobs() == []
    assert await driver.renew(new) is True
    assert await driver.ack(new) is True


async def test_a_job_that_kills_its_workers_fails_after_its_tries(driver: Any) -> None:
    mgr = manager(driver)
    await mgr.dispatch(Work("killer"))
    for _ in range(2):  # two workers take the job and die
        assert await driver.pop(["default"]) is not None
        await asyncio.sleep(0.35)
    worker = Worker(mgr, once=True)
    await worker.run()
    assert events == []
    assert worker.failed_count == 1
    [failed] = await driver.failed_jobs()
    assert "without finishing" in failed["exception"]


async def test_an_unreadable_record_becomes_a_failed_job(driver: Any) -> None:
    mgr = manager(driver)
    if isinstance(driver, MemoryDriver):
        pytest.skip("keeps envelopes as objects")
    await mgr.dispatch(Work("damaged"))
    if isinstance(driver, RedisDriver):
        [key] = [k for k in await driver.scan_keys() if b"payload:" in k]
        await driver.client.set(key, "{broken")
    else:
        await driver._db.exec("UPDATE jobs SET payload = '{broken'")
    await mgr.dispatch(Work("healthy"))

    assert await Worker(mgr, stop_when_empty=True).run() == 2
    assert events == ["healthy"]
    [failed] = await driver.failed_jobs()
    assert UNREADABLE_JOB in failed["payload"]
    assert "{broken" in failed["payload"]


async def test_redis_settles_a_job_even_if_the_client_sends_the_script_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with redis_driver(require_redis()) as driver:
        for number in range(2):
            await driver.push(JobEnvelope(id=str(number), job_name="work", payload={}))
        first, second = await driver.pop(["default"]), await driver.pop(["default"])
        assert first is not None
        assert second is not None
        run_script = driver.client.eval

        async def resend(*args: Any) -> Any:  # as after a reply that was lost
            await run_script(*args)
            return await run_script(*args)

        monkeypatch.setattr(driver.client, "eval", resend)
        assert await driver.ack(first[0])
        assert not await driver.ack(first[0])
        assert await driver.fail(*second, RuntimeError("boom"))
        assert await driver.failed_count() == 1


async def test_redis_clears_a_long_queue_but_not_the_running_job() -> None:
    async with redis_driver(require_redis()) as driver:
        for number in range(1101):
            await driver.push(JobEnvelope(id=str(number), job_name="work", payload={}))
        running = await driver.pop(["default"])
        assert running is not None
        assert await driver.clear() == 1100
        assert await driver.size() == 0
        assert await driver.ack(running[0])


async def test_redis_moves_more_due_jobs_than_lua_can_unpack() -> None:
    async with redis_driver(require_redis()) as driver:
        jobs = {f"job-{n}": 1 for n in range(9000)}
        await driver.client.zadd(driver._delayed_k("default"), jobs)
        assert await driver.pop(["default"]) is None  # the IDs have no payload, so none is a job
        assert await driver.size("default") == 8500


async def test_a_lapsed_job_leaves_its_batch_chain_and_lock_alone() -> None:
    cache = CacheManager({"default": MemoryStore()})
    driver = MemoryDriver(retry_after=0.05)
    mgr = manager(driver, cache=cache)
    await mgr.dispatch(UniqueWork("first"))
    popped = await driver.pop(["default"])
    assert popped is not None
    receipt, envelope = popped
    envelope = replace(envelope, chain=(mgr._build_envelope(Work("next"))[0].to_dict(),))
    await asyncio.sleep(0.06)
    assert await driver.pop(["default"]) is not None  # a second worker has the job now

    await execute_envelope(mgr, envelope, driver=driver, receipt_id=receipt, connection="main")
    assert await driver.size("default") == 0
    assert await mgr.dispatch(UniqueWork("second")) is None


async def test_a_jobs_own_cancelled_error_only_fails_that_job() -> None:
    driver = MemoryDriver()
    mgr = manager(driver)
    await mgr.dispatch(SelfCancelling())
    await mgr.dispatch(Work("after"))
    worker = Worker(mgr, stop_when_empty=True)
    assert await worker.run() == 2
    assert (worker.failed_count, worker.succeeded_count) == (1, 1)
    assert "cancelled by its own code" in (await driver.failed_jobs())[0]["exception"]


async def test_a_job_that_cancels_its_own_task_fails_after_its_tries() -> None:
    @job(tries=2, backoff=0.0)
    async def cancels() -> None:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        await asyncio.sleep(0)

    driver = MemoryDriver()
    mgr = manager(driver)
    mgr.register_job(cancels)
    await mgr.dispatch(cancels())
    await mgr.dispatch(Work("after"))
    worker = Worker(mgr, stop_when_empty=True)
    assert await worker.run() == 3
    assert events == ["after"]
    assert await driver.failed_count() == 1


async def test_a_cancelled_worker_still_stops_at_once() -> None:
    mgr = manager(MemoryDriver())
    await mgr.dispatch(Work("long", seconds=30))
    task = asyncio.create_task(Worker(mgr, shutdown_timeout=0).run())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_stopping_worker_gives_an_interrupted_job_back(driver: Any) -> None:
    mgr = manager(driver)
    envelope = await mgr.dispatch(Work("interrupted", seconds=30))
    assert envelope is not None
    for _ in range(envelope.max_tries + 1):  # more deploys than the job has tries
        worker = Worker(mgr, shutdown_timeout=0)
        task = asyncio.create_task(worker.run())
        count = len(events)
        while len(events) == count:
            await asyncio.sleep(0.01)
        worker.stop()
        await task
    popped = await driver.pop(["default"])
    assert popped is not None
    assert popped[1].attempts == 1


async def test_an_interrupted_sync_job_waits_for_its_thread() -> None:
    driver = MemoryDriver(retry_after=0.3)
    mgr = manager(driver)
    await mgr.dispatch(stuck(), queue="default")
    worker = Worker(mgr, shutdown_timeout=0)
    task = asyncio.create_task(worker.run())
    await asyncio.sleep(0.02)  # the job times out only after 0.05 seconds
    worker.stop()
    await task
    try:
        assert await driver.pop(["default"]) is None
        await asyncio.sleep(0.35)
        popped = await driver.pop(["default"])
        assert popped is not None
        assert popped[1].attempts == 1
    finally:
        gate.set()


async def test_a_timed_out_sync_job_is_not_retried_while_its_thread_runs() -> None:
    @job(tries=2, backoff=0.0, timeout=0.02)
    def slow() -> None:
        events.append("slow")
        gate.wait(5.0)

    driver = MemoryDriver(retry_after=0.3)
    mgr = manager(driver)
    mgr.register_job(slow)
    await mgr.dispatch(slow())
    try:
        await Worker(mgr, once=True).run()
        assert await Worker(mgr, once=True).run() == 0
        await asyncio.sleep(0.35)
        assert await Worker(mgr, once=True).run() == 1
        assert events == ["slow", "slow"]
    finally:
        gate.set()


async def test_a_driver_that_cannot_renew_runs_a_lapsed_job_again() -> None:
    class Plain:
        """Only the required methods of a driver."""

        def __init__(self) -> None:
            inner = MemoryDriver(retry_after=0.05)
            self.push, self.pop = inner.push, inner.pop
            self.ack, self.release = inner.ack, inner.release

    driver = Plain()
    mgr = manager(driver)
    await mgr.dispatch(SelfCancelling())  # tries=1
    await driver.pop(["default"])
    await asyncio.sleep(0.06)
    popped = await driver.pop(["default"])
    assert popped is not None
    with pytest.raises(QueueError, match="cancelled by its own code"):
        await execute_envelope(
            mgr, popped[1], driver=driver, receipt_id=popped[0], connection="main", rethrow=True
        )


async def test_a_stale_receipt_never_matches_a_later_job(driver: Any) -> None:
    mgr = manager(driver)
    await mgr.dispatch(Work("a"))
    stale, _ = await driver.pop(["default"])
    await asyncio.sleep(0.35)
    second, _ = await driver.pop(["default"])
    assert await driver.ack(second)
    await mgr.dispatch(Work("b"))  # SQLite gives it the ID of the first job
    current, _ = await driver.pop(["default"])
    assert await driver.ack(stale) is False
    assert await driver.ack(current) is True


async def test_a_worker_uses_the_managers_default_queue() -> None:
    mgr = manager(MemoryDriver(), default_queue="work")
    await mgr.dispatch(quick())
    assert await Worker(mgr, stop_when_empty=True).run() == 1


async def test_clearing_a_queue_leaves_running_jobs_alone(driver: Any) -> None:
    mgr = manager(
        driver, cache=CacheManager({"default": MemoryStore()}), allow_local_cache_for_unique=True
    )
    lapses_after, driver._retry_after = driver._retry_after, 30.0  # also on a busy machine
    await mgr.dispatch(UniqueWork("running", seconds=0.5))
    task = asyncio.create_task(Worker(mgr, once=True).run())
    while not events:
        await asyncio.sleep(0.01)
    await mgr.dispatch(Work("waiting"))
    assert await driver.clear("default") == 1
    assert await task == 1
    assert await mgr.dispatch(UniqueWork("again")) is not None  # the lock was released

    driver._retry_after = lapses_after
    assert await driver.pop(["default"]) is not None  # its worker dies
    await asyncio.sleep(0.35)
    assert await driver.clear("default") == 1
    assert await driver.pop(["default"]) is None


async def test_a_jobs_own_timeout_error_is_not_the_job_timeout() -> None:
    mgr = manager(MemoryDriver())
    envelope, _ = mgr._build_envelope(OwnTimeout())
    with pytest.raises(TimeoutError, match="socket timed out"):
        await execute_envelope(mgr, envelope, rethrow=True)
    envelope, _ = mgr._build_envelope(stuck())
    with pytest.raises(JobTimeoutError):
        await execute_envelope(mgr, envelope, rethrow=True)
    gate.set()


async def test_stuck_threads_do_not_block_later_jobs() -> None:
    mgr = manager(MemoryDriver())
    for _ in range(12):
        await mgr.dispatch(stuck())
    await mgr.dispatch(quick())
    try:
        async with asyncio.timeout(4.0):
            await Worker(mgr, stop_when_empty=True).run()
        assert events == ["quick"]
    finally:
        gate.set()


async def test_free_slots_take_new_jobs_while_a_long_one_runs() -> None:
    mgr = manager(MemoryDriver())
    await mgr.dispatch(Work("long", seconds=1.0))
    worker = Worker(mgr, concurrency=2, max_jobs=2)
    running = asyncio.create_task(worker.run())
    await asyncio.sleep(0.1)
    started = time.perf_counter()
    await mgr.dispatch(Work("short"))
    while "short" not in events:
        await asyncio.sleep(0.01)
    assert time.perf_counter() - started < 0.7
    assert await running == 2


class FlakyDriver(MemoryDriver):
    def __init__(self, fail_on: set[int]) -> None:
        super().__init__()
        self.polls = 0
        self.fail_on = fail_on

    async def pop(self, queues: Any) -> Any:
        self.polls += 1
        if self.polls in self.fail_on:
            raise ConnectionError("queue is down")
        return await super().pop(queues)


async def test_the_worker_survives_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("karu.queue.worker._MIN_ERROR_DELAY", 0.01)
    mgr = manager(FlakyDriver({2, 3}))
    worker = Worker(mgr, max_jobs=1)
    running = asyncio.create_task(worker.run())
    await asyncio.sleep(0.05)
    await mgr.dispatch(Work("after the outage"))
    async with asyncio.timeout(3.0):
        assert await running == 1
    assert events == ["after the outage"]


async def test_a_failing_first_poll_stops_the_worker() -> None:
    with pytest.raises(ConnectionError):
        await Worker(manager(FlakyDriver({1}))).run()
    with pytest.raises(ConnectionError):
        await Worker(manager(FlakyDriver({1})), once=True).run()


async def test_a_failed_batch_job_runs_when_it_is_retried() -> None:
    driver = MemoryDriver()
    mgr = manager(driver)
    batch = await mgr.batch([Work("in batch", fail=True)]).dispatch()
    for _ in range(2):
        await Worker(mgr, once=True).run()
    stored = await mgr.batches.find(batch.id)
    assert stored is not None
    assert stored.cancelled()
    [failed] = await driver.failed_jobs()
    events.clear()
    await mgr.retry_failed(failed["uuid"])
    await Worker(mgr, once=True).run()
    assert events == ["in batch"]


async def test_retrying_a_unique_job_that_is_queued_again_is_refused() -> None:
    driver = MemoryDriver()
    mgr = manager(driver, cache=CacheManager({"default": MemoryStore()}))
    await mgr.dispatch(UniqueWork("first", fail=True))
    popped = await driver.pop(["default"])
    assert popped is not None
    receipt, envelope = popped
    uuid_ = await driver.fail(receipt, envelope, RuntimeError("boom"), connection="main")
    with pytest.raises(QueueError, match="already queued"):
        await mgr.retry_failed(uuid_)
    assert await driver.find_failed(uuid_) is not None


async def test_retrying_a_job_of_a_removed_connection_is_refused() -> None:
    driver = MemoryDriver()
    mgr = manager(driver)
    await mgr.dispatch(Work("orphan"))
    popped = await driver.pop(["default"])
    assert popped is not None
    failed = await driver.fail(*popped, RuntimeError("boom"), connection="gone")
    with pytest.raises(QueueError, match="'gone' no longer exists"):
        await mgr.retry_failed(failed)
