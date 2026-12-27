"""A worker with old code keeps the jobs that only newer code knows, and logs every failing job."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from karu import App, Options
from karu._internal.clock import FrozenClock
from karu.config import read_testing_env
from karu.queue import JobEnvelope, JobFailed, MemoryDriver, QueueManager, Worker, job

RAN: list[str] = []


@job(name="newer.report")
async def report(month: str) -> None:
    RAN.append(month)


@dataclass
class _Logger:
    lines: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def warning(self, event: str, **fields: Any) -> None:
        self.lines.append((event, fields))

    info = debug = error = warning

    def named(self, event: str) -> list[dict[str, Any]]:
        return [fields for name, fields in self.lines if name == event]


@dataclass
class _FakeApp:
    logger: _Logger = field(default_factory=_Logger)


@pytest.fixture
def clock() -> FrozenClock:
    RAN.clear()
    return FrozenClock(datetime(2026, 6, 1, tzinfo=UTC))


async def _work(manager: QueueManager) -> int:
    return await Worker(manager, stop_when_empty=True).run()


def _managers(clock: FrozenClock) -> tuple[QueueManager, QueueManager, MemoryDriver, _Logger]:
    """The same queue, seen by old code and by new code."""
    driver, app = MemoryDriver(clock=clock), _FakeApp()
    old = QueueManager(app=app, drivers={"memory": driver}, default="memory", clock=clock)
    new = QueueManager(drivers={"memory": driver}, default="memory", clock=clock)
    new.register_job(report)
    return old, new, driver, app.logger


async def test_a_job_that_old_code_took_runs_on_the_new_worker(clock: FrozenClock) -> None:
    old, new, driver, logger = _managers(clock)
    await new.dispatch(report("May"))
    for _ in range(5):  # more often than it has tries
        assert await _work(old) == 1
        assert await _work(old) == 0
        clock.travel(timedelta(seconds=31))
    assert await driver.failed_jobs() == []
    [line] = logger.named("queue.job.unknown")  # not one for each time
    assert line["job"] == "newer.report"
    assert "Options(jobs=[...])" in line["error"]

    assert await _work(new) == 1
    assert RAN == ["May"]


async def test_a_job_that_no_worker_knows_fails_and_can_be_retried(clock: FrozenClock) -> None:
    old, new, driver, logger = _managers(clock)
    await new.dispatch(report("May"))
    await _work(old)
    clock.travel(timedelta(minutes=10))
    await _work(old)
    [failed] = await driver.failed_jobs()
    assert "newer.report" in failed["exception"]
    [line] = logger.named("queue.job.failed")
    assert line["error"].startswith("UnknownJobError: ")

    await old.retry_failed(failed["uuid"])
    await _work(old)  # the ten minutes start again
    assert await driver.failed_jobs() == []


async def test_an_unreadable_job_fails_at_once_and_is_logged(clock: FrozenClock) -> None:
    old, _, driver, logger = _managers(clock)
    await driver.push(JobEnvelope(id="1", job_name="karu.queue.unreadable", payload={"raw": "{"}))
    await _work(old)
    assert len(await driver.failed_jobs()) == 1
    assert len(logger.named("queue.job.failed")) == 1


async def test_a_job_whose_workers_died_is_logged(clock: FrozenClock) -> None:
    _, new, driver, _ = _managers(clock)
    logger = _Logger()
    new.app = _FakeApp(logger)
    await driver.push(JobEnvelope(id="1", job_name="newer.report", payload={}, attempts=3))
    await _work(new)
    assert len(await driver.failed_jobs()) == 1
    [line] = logger.named("queue.job.failed")
    assert "may have been killed" in line["error"]
    assert RAN == []


async def test_an_event_for_a_listener_of_newer_code_waits(clock: FrozenClock) -> None:
    failures: list[JobFailed] = []
    app = App(Options(env=read_testing_env({"QUEUE_DRIVER": "memory"})))
    app.set_clock(clock)
    app.events.listen(JobFailed, failures.append)
    async with app:
        await app.queue.push_raw_envelope(
            JobEnvelope(
                id="1",
                job_name="karu.event.queued_listener",
                payload={"listener_name": "newer.listener", "event_data": {}},
                max_tries=1,
            )
        )
        assert await _work(app.queue) == 1
        assert failures == []
        assert await app.queue.pending_count("default") == 1
        clock.travel(timedelta(minutes=10))
        assert await _work(app.queue) == 1
        assert len(failures) == 1
