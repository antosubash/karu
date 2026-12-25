"""Failed jobs, as code outside the queue reads them."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu.cache import CacheManager, MemoryStore
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.queue import (
    DatabaseDriver,
    FailedJob,
    JobEnvelope,
    MemoryDriver,
    QueueError,
    QueueManager,
    RedisDriver,
    create_queue_tables,
)
from karu.queue.contracts import decode_reserved, format_job_exception
from karu.redis import Connections
from karu.schema import Schema
from karu.testing import record_queries
from karu.testing.services import require_redis

START = datetime(2026, 1, 2, tzinfo=UTC)


@asynccontextmanager
async def _driver(kind: str, clock: FrozenClock) -> AsyncGenerator[Any]:
    if kind == "memory":
        yield MemoryDriver(clock=clock)
    elif kind == "database":
        db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
        try:
            await create_queue_tables(Schema(db))
            yield DatabaseDriver(db, clock=clock)
        finally:
            await db.close()
    else:
        redis = Connections({"default": require_redis()})
        driver = RedisDriver(redis.from_(), prefix=f"karu-test:{uuid4().hex}:", clock=clock)
        try:
            yield driver
        finally:
            await driver.flush_failed()
            await redis.close()


@pytest.mark.parametrize("kind", ["memory", "database", "redis"])
async def test_failed_jobs_are_read_newest_first(kind: str) -> None:
    clock = FrozenClock(START)
    async with _driver(kind, clock) as driver:
        queue = QueueManager({"main": driver}, default="main")
        for number in range(3):
            await driver.push(JobEnvelope(id="", job_name=f"job-{number}", payload={"n": number}))
            receipt, envelope = await driver.pop(("default",))
            await driver.fail(receipt, envelope, ValueError(f"no {number}"), connection="main")
            clock.travel(timedelta(minutes=1))
        failed = await queue.failed_jobs(limit=2)
        assert [job.job_name for job in failed] == ["job-2", "job-1"]
        assert [job.job_name for job in await queue.failed_jobs()] == ["job-2", "job-1", "job-0"]

        newest = failed[0]
        assert newest.arguments == {"n": 2}
        assert (newest.connection, newest.queue) == ("main", "default")
        assert newest.error == "ValueError: no 2"
        assert newest.failed_at == datetime(2026, 1, 2, 0, 2, tzinfo=UTC)
        assert await queue.find_failed(newest.uuid) == newest
        assert await queue.forget_failed(newest.uuid)
        assert not await queue.forget_failed(newest.uuid)
        assert await queue.find_failed(newest.uuid) is None


async def _fail(driver: Any, name: str = "job", payload: dict[str, Any] | None = None) -> str:
    await driver.push(JobEnvelope(id="", job_name=name, payload=payload or {}))
    return await driver.fail(*await driver.pop(("default",)), ValueError("no"), connection="main")


async def test_redis_finds_the_newest_without_reading_the_others() -> None:
    clock = FrozenClock(START)
    async with _driver("redis", clock) as driver:
        uuids = []
        for _number in range(4):
            uuids.append(await _fail(driver))
            clock.travel(timedelta(minutes=1))
        read = AsyncMock(wraps=driver.failed_jobs)
        driver.failed_jobs = read
        assert [r["uuid"] for r in await driver.latest_failed(2)] == [uuids[3], uuids[2]]
        read.assert_not_awaited()

        # What an older version stored has no time of its own, and what it deleted still has one.
        await driver._client.zrem(driver._failed_times_k(), uuids[2])
        assert [r["uuid"] for r in await driver.latest_failed(2)] == [uuids[3], uuids[2]]
        # Both at once leave as many times as jobs.
        await driver._client.zrem(driver._failed_times_k(), uuids[2])
        await driver._client.hdel(driver._failed_k(), uuids[3])
        assert [r["uuid"] for r in await driver.latest_failed(2)] == [uuids[2], uuids[1]]
        assert await driver.forget_failed(uuids[2])
        assert await driver._client.zcard(driver._failed_times_k()) == 2
        await driver.flush_failed()
        assert await driver._client.zcard(driver._failed_times_k()) == 0


async def test_two_clicks_queue_a_failed_job_once() -> None:
    driver = MemoryDriver()
    cache = CacheManager({"default": MemoryStore()})
    queue = QueueManager({"main": driver}, default="main", cache=cache)
    failed = await _fail(driver)
    record = await driver.find_failed(failed)
    driver.find_failed = AsyncMock(return_value=record)  # both read it before either is done
    await queue.retry_failed(failed)
    with pytest.raises(QueueError, match="being retried already"):
        await queue.retry_failed(failed)
    assert await driver.size() == 1


async def test_a_retry_that_failed_can_be_tried_again() -> None:
    driver = MemoryDriver()
    cache = CacheManager({"default": MemoryStore()})
    queue = QueueManager({"main": driver}, default="main", cache=cache)
    failed = await _fail(driver)
    with patch.object(driver, "push", side_effect=OSError), pytest.raises(OSError):
        await queue.retry_failed(failed)
    await queue.retry_failed(failed)
    assert await driver.size() == 1


async def test_an_unreadable_job_cannot_be_retried() -> None:
    driver = MemoryDriver()
    queue = QueueManager({"main": driver}, default="main")
    failed = await _fail(driver)
    driver._failed[failed]["payload"] = "{"
    with pytest.raises(QueueError, match="can't be read"):
        await queue.retry_failed(failed)


async def test_a_job_that_the_worker_could_not_read_cannot_be_retried() -> None:
    driver = MemoryDriver()
    queue = QueueManager({"main": driver}, default="main")
    broken = decode_reserved("{SECRET", job_id="1", queue="default", attempts=1)
    failed = await _fail(driver, broken.job_name, broken.payload)
    with pytest.raises(QueueError, match="can't be read"):
        await queue.retry_failed(failed)
    job = await queue.find_failed(failed)
    assert job is not None
    assert (job.job_name, job.arguments) == ("", {})


async def test_the_older_failed_jobs_stay_in_the_database() -> None:
    async with _driver("database", FrozenClock(START)) as driver:
        queue = QueueManager({"main": driver}, default="main")
        with record_queries(driver._db) as queries:
            await queue.failed_jobs(limit=5)
    assert any("LIMIT" in query.sql for query in queries)


async def test_a_connection_that_stores_no_failed_jobs() -> None:
    queue = QueueManager()
    assert await queue.failed_jobs() == []
    assert await queue.find_failed("x") is None
    assert not await queue.forget_failed("x")


def test_a_record_that_cannot_be_read() -> None:
    job = FailedJob.from_record({"uuid": "x", "payload": "{", "failed_at": "soon"})
    assert (job.job_name, job.arguments, job.failed_at, job.error) == ("", {}, None, "-")


def test_what_the_log_hides_stays_out() -> None:
    envelope = JobEnvelope(id="1", job_name="x", payload={}, hidden_log_attrs=(("note", "SECRET"),))
    assert "SECRET" not in repr(FailedJob.from_record({"payload": envelope.to_json()}))


def _raise_group() -> None:
    try:
        raise KeyError("first")
    except KeyError as exc:
        raise ExceptionGroup("two\nthings", [ValueError("a"), TypeError("b")]) from exc


def _raise_after_group() -> None:
    try:
        raise ExceptionGroup("two\n\nthings", [ValueError("a")])
    except ExceptionGroup as exc:
        raise RuntimeError("after group") from exc


def _raise_quoting() -> None:
    raise ValueError("remote:\nTraceback (most recent call last):\n  File x\nFoo: y")


def _raise_quoting_chained() -> None:
    import traceback

    try:
        try:
            raise ZeroDivisionError("division by zero")
        except ZeroDivisionError as exc:
            raise ValueError("inner cause") from exc
    except ValueError:
        embedded = traceback.format_exc()
        raise RuntimeError(f"worker failed:\n{embedded}") from None


@pytest.mark.parametrize(
    ("fail", "error"),
    [
        (_raise_group, "ExceptionGroup: two\nthings (2 sub-exceptions)"),
        (_raise_after_group, "RuntimeError: after group"),
        (
            _raise_quoting,
            "ValueError: remote:\nTraceback (most recent call last):\n  File x\nFoo: y",
        ),
    ],
)
def test_the_error_is_the_one_that_was_raised(fail: Callable[[], None], error: str) -> None:
    with pytest.raises((ExceptionGroup, ValueError, RuntimeError)) as caught:
        fail()
    job = FailedJob.from_record({"exception": format_job_exception(caught.value)})
    assert job.error == error


def test_quoted_chained_traceback_keeps_outer_error() -> None:
    from karu.queue._failed_fmt import format_failed_records

    with pytest.raises(RuntimeError) as caught:
        _raise_quoting_chained()
    raw = format_job_exception(caught.value)
    job = FailedJob.from_record({"exception": raw})
    assert job.error.startswith("RuntimeError: worker failed:")
    (row,) = format_failed_records([FailedJob.from_record({"uuid": "u", "exception": raw})])
    assert row["exception"] == "RuntimeError: worker failed:"


async def test_task_group_and_unraised_exception_group_summaries() -> None:
    import asyncio

    from karu.queue._failed_fmt import format_failed_records

    async def boom() -> None:
        raise ValueError("inner boom")

    with pytest.raises(ExceptionGroup) as caught:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(boom())

    raw = format_job_exception(caught.value)
    (row,) = format_failed_records([FailedJob.from_record({"uuid": "u", "exception": raw})])
    assert row["exception"] == "ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)"

    unraised = ExceptionGroup("unhandled errors in a TaskGroup", [ValueError("x")])
    raw_unraised = format_job_exception(unraised)
    (row_unraised,) = format_failed_records(
        [FailedJob.from_record({"uuid": "u", "exception": raw_unraised})]
    )
    assert (
        row_unraised["exception"]
        == "ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)"
    )
