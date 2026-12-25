"""``app.queue.waiting_since()``: queues whose jobs no worker takes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from karu import App, Options
from karu.config import read_testing_env
from karu.queue import MemoryDriver, job
from karu.testing import TestClient

START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


@job(name="waits", queue="mail")
async def waits() -> None: ...


async def test_the_first_waiting_job_of_each_queue_counts() -> None:
    env = read_testing_env({"QUEUE_DRIVER": "memory"})
    options = Options(env=env, jobs=(waits,), queue_connections={"memory": MemoryDriver()})
    async with TestClient(App(options)) as client:
        client.freeze_time(START)
        queue = client.app.queue
        assert await queue.waiting_since() == {}
        await queue.dispatch(waits())
        client.travel(timedelta(minutes=5))
        await queue.dispatch(waits())
        assert await queue.waiting_since() == {"mail": START}
        assert await queue.waiting_since(connection="sync") == {}


async def test_a_job_of_a_dead_worker_waits_again() -> None:
    options = Options(env=read_testing_env(), jobs=(waits,))
    async with TestClient(App(options)) as client:
        client.freeze_time(START)
        queue, driver = client.app.queue, MemoryDriver(retry_after=60, clock=client.app.clock)
        queue.register_driver("memory", driver)
        await queue.dispatch(waits(), connection="memory")
        assert await driver.pop(("mail",))
        client.travel(timedelta(seconds=59))
        assert await queue.waiting_since(connection="memory") == {}
        client.travel(timedelta(minutes=5))
        lapsed = START + timedelta(seconds=60)
        assert await queue.waiting_since(connection="memory") == {"mail": lapsed}
