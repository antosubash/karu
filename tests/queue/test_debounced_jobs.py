"""Debounced jobs: the latest dispatch of a group runs, on every queue driver."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options
from karu._internal.clock import FrozenClock
from karu._internal.errors import StartupError
from karu._internal.json import SecretStr
from karu.cache import CacheManager, FileStore, MemoryStore
from karu.cache.stores_extra import DiscardStore
from karu.config.env import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.queue import (
    DatabaseDriver,
    MemoryDriver,
    QueueError,
    QueueManager,
    RedisDriver,
    SyncDriver,
    Worker,
    create_queue_tables,
    execute_envelope,
    job,
)
from karu.redis import Connections
from karu.redis.stores import RedisCacheStore
from karu.schema import Schema
from karu.testing import QueueFake
from karu.testing.services import require_redis

runs: list[str] = []


@job(debounce_for=30, max_wait=120, backoff=(5.0,))
@dataclass
class Reindex:
    post: int
    note: str
    fail: bool = False

    def debounce_id(self) -> str:
        return str(self.post)

    async def handle(self) -> None:
        runs.append(f"{self.post}:{self.note}")
        if self.fail and runs.count(f"{self.post}:{self.note}") == 1:
            raise RuntimeError("first attempt fails")


@dataclass
class Setup:
    queue: QueueManager
    driver: Any
    clock: FrozenClock

    async def dispatch(self, *args: Any, **kwargs: Any) -> None:
        assert await self.queue.dispatch(Reindex(*args, **kwargs)) is not None

    async def after(self, seconds: float) -> list[str]:
        """Travel, drain the queue, and return what ran."""
        self.clock.travel(timedelta(seconds=seconds))
        start = len(runs)
        await Worker(self.queue, stop_when_empty=True, log_jobs=False).run()
        return runs[start:]


@pytest.fixture(params=["memory", "database", "redis"])
async def setup(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Setup]:
    runs.clear()
    clock = FrozenClock(datetime(2026, 7, 1, tzinfo=UTC))
    closers: list[Any] = []
    store: Any = MemoryStore(clock=clock)
    if request.param == "database":
        db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'q.db'}")))
        await create_queue_tables(Schema(db))
        driver: Any = DatabaseDriver(db, clock=clock)
        store = FileStore(tmp_path / "cache", clock=clock)
        closers.append(db)
    elif request.param == "redis":
        conns = Connections({"default": require_redis()})
        prefix = f"karu-test:{uuid.uuid4().hex}:"
        driver = RedisDriver(conns.from_(), prefix=prefix, clock=clock)
        store = RedisCacheStore(conns.from_(), prefix=f"{prefix}cache:", clock=clock)
        closers.append(conns)
    else:
        driver = MemoryDriver(clock=clock)
    cache = CacheManager({"default": store}, clock=clock)
    queue = QueueManager({"q": driver}, default="q", cache=cache, clock=clock)
    queue.register_job(Reindex)
    try:
        yield Setup(queue, driver, clock)
    finally:
        await driver.clear("default")
        for closer in closers:
            await closer.close()


async def test_burst_runs_only_the_latest_dispatch(setup: Setup) -> None:
    for note in ("a", "b", "c"):
        await setup.dispatch(1, note)
        assert await setup.after(10) == []
    assert await setup.after(19) == []
    assert await setup.after(1) == ["1:c"]
    assert await setup.after(300) == []

    await setup.dispatch(1, "later")
    assert await setup.after(30) == ["1:later"]


async def test_groups_are_separate_and_bulk_keeps_the_last(setup: Setup) -> None:
    await setup.queue.bulk([Reindex(1, "a"), Reindex(2, "x"), Reindex(1, "b")])
    assert sorted(await setup.after(30)) == ["1:b", "2:x"]


async def test_max_wait_caps_the_delay(setup: Setup) -> None:
    ran: list[tuple[int, list[str]]] = []
    for second in range(0, 160, 20):
        await setup.dispatch(1, str(second))
        if got := await setup.after(20):
            ran.append((second + 20, got))
    # The dispatch at 100s would normally wait until 130s, but 120s is the limit.
    assert ran == [(120, ["1:100"])]
    assert await setup.after(10) == ["1:140"]


async def test_dispatch_after_max_wait_runs_immediately(setup: Setup) -> None:
    await setup.dispatch(1, "old")
    setup.clock.travel(timedelta(seconds=500))  # no worker was running
    await setup.dispatch(1, "new")
    assert await setup.after(0) == ["1:new"]


async def test_surviving_job_is_retried_unless_a_newer_one_arrives(setup: Setup) -> None:
    await setup.dispatch(1, "a", fail=True)
    assert await setup.after(30) == ["1:a"]
    assert await setup.after(5) == ["1:a"]

    await setup.dispatch(2, "b", fail=True)
    assert await setup.after(30) == ["2:b"]
    await setup.dispatch(2, "c")
    assert await setup.after(5) == []
    assert await setup.after(25) == ["2:c"]


async def test_older_dispatch_is_dropped_even_after_the_latest_ran(setup: Setup) -> None:
    await setup.dispatch(1, "a")
    await setup.dispatch(1, "b")
    setup.clock.travel(timedelta(seconds=30))
    popped = [await setup.driver.pop(("default",)) for _ in range(2)]
    newest_first = sorted(popped, key=lambda item: item[1].payload["note"], reverse=True)

    for receipt_id, envelope in newest_first:  # two workers, the newer dispatch finishing first
        await execute_envelope(setup.queue, envelope, driver=setup.driver, receipt_id=receipt_id)
    assert runs == ["1:b"]
    assert await setup.driver.pop(("default",)) is None


async def test_chains_and_batches_run_every_job(setup: Setup) -> None:
    await setup.queue.dispatch_chain([Reindex(1, "a"), Reindex(1, "b")])
    assert await setup.after(0) == ["1:a", "1:b"]
    if setup.driver.__class__ is MemoryDriver:
        await setup.queue.dispatch_batch([Reindex(1, "c"), Reindex(1, "d")])
        assert sorted(await setup.after(0)) == ["1:c", "1:d"]


async def test_failed_push_keeps_the_previous_dispatch(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await setup.dispatch(1, "a")

    async def refuse(*_: Any) -> None:
        raise ConnectionError("queue is down")

    with monkeypatch.context() as patch:
        patch.setattr(setup.driver.__class__, "push", refuse)
        with pytest.raises(ConnectionError):
            await setup.dispatch(1, "b")
    assert await setup.after(30) == ["1:a"]


async def test_max_wait_holds_when_workers_are_behind(setup: Setup) -> None:
    for second in range(0, 150, 5):  # a dispatch every 5 seconds and no free worker
        await setup.dispatch(1, str(second))
        setup.clock.travel(timedelta(seconds=5))
    # 120 is the first dispatch past the limit. 145 is not due yet.
    assert await setup.after(0) == ["1:120"]
    assert await setup.after(30) == ["1:145"]


async def test_bulk_after_max_wait_still_runs_only_the_latest(setup: Setup) -> None:
    await setup.dispatch(1, "old")
    setup.clock.travel(timedelta(seconds=500))
    await setup.queue.bulk([Reindex(1, note) for note in ("a", "b", "c")])
    assert await setup.after(0) == ["1:c"]
    assert await setup.after(60) == []


async def test_max_wait_applies_to_a_fractional_window() -> None:
    clock = FrozenClock(datetime(2026, 7, 1, tzinfo=UTC))
    cache = CacheManager({"default": MemoryStore(clock=clock)}, clock=clock)
    queue = QueueManager({"q": MemoryDriver(clock=clock)}, default="q", cache=cache, clock=clock)
    seen: list[int] = []

    @queue.register_job
    @job(debounce_for=0.2, max_wait=1)
    async def fractional(n: int) -> None:
        seen.append(n)

    for n in range(15):
        await queue.dispatch(fractional(n=n))
        clock.travel(timedelta(seconds=0.1))
        await Worker(queue, stop_when_empty=True, log_jobs=False).run()
    assert len(seen) == 1


async def test_a_longer_own_delay_is_kept_and_remembered(setup: Setup) -> None:
    day = 86400.0
    assert await setup.queue.dispatch(Reindex(1, "alone"), delay=3600) is not None
    assert await setup.after(3599) == []
    assert await setup.after(1) == ["1:alone"]

    assert await setup.queue.dispatch(Reindex(2, "old"), delay=5 * day) is not None
    await setup.dispatch(2, "new")
    assert await setup.after(30) == ["2:new"]
    assert await setup.after(5 * day) == []


async def test_unreachable_cache_does_not_lose_the_job(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*_: Any, **__: Any) -> None:
        raise ConnectionError("cache is down")

    await setup.dispatch(1, "a")
    with monkeypatch.context() as patch:
        patch.setattr(CacheManager, "get", refuse)
        assert await setup.after(30) == ["1:a"]

    await setup.dispatch(2, "a")
    setup.clock.travel(timedelta(seconds=1))
    with monkeypatch.context() as patch:
        patch.setattr(CacheManager, "compare_and_swap", refuse)
        await setup.dispatch(2, "b")
    assert await setup.after(30) == ["2:a", "2:b"]


async def test_rolled_back_dispatch_keeps_the_previous_one(tmp_path: Path) -> None:
    runs.clear()
    clock = FrozenClock(datetime(2026, 7, 1, tzinfo=UTC))
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'q.db'}")))
    try:
        await create_queue_tables(Schema(db))
        cache = CacheManager({"default": FileStore(tmp_path / "cache", clock=clock)}, clock=clock)
        driver = DatabaseDriver(db, clock=clock)
        queue = QueueManager({"q": driver}, default="q", cache=cache, clock=clock)
        queue.register_job(Reindex)
        setup = Setup(queue, driver, clock)
        await setup.dispatch(1, "a")
        with pytest.raises(RuntimeError, match="undo"):
            async with db.transaction():
                await queue.dispatch(Reindex(1, "b"), after_commit=False)
                raise RuntimeError("undo")
        assert await setup.after(30) == ["1:a"]

        await setup.dispatch(1, "c")
        async with db.transaction():
            await queue.dispatch(Reindex(1, "d"), after_commit=False)
        assert await setup.after(30) == ["1:d"]
    finally:
        await db.close()


async def test_discard_cache_is_refused() -> None:
    cache = CacheManager({"default": DiscardStore()})
    queue = QueueManager({"q": MemoryDriver()}, default="q", cache=cache)
    queue.register_job(Reindex)
    with pytest.raises(QueueError, match="discard"):
        await queue.dispatch(Reindex(1, "a"))

    env = read_testing_env({"QUEUE_DRIVER": "database", "CACHE_DRIVER": "discard"})
    with pytest.raises(StartupError, match="stores nothing"):
        App(Options(env=env, jobs=(Reindex,)))
    App(Options(env=read_testing_env({"CACHE_DRIVER": "discard"}), jobs=(Reindex,)))


async def test_failed_job_retried_by_hand_always_runs() -> None:
    clock = FrozenClock(datetime(2026, 7, 1, tzinfo=UTC))
    driver = MemoryDriver(clock=clock)
    cache = CacheManager({"default": MemoryStore(clock=clock)}, clock=clock)
    queue = QueueManager({"q": driver}, default="q", cache=cache, clock=clock)
    seen: list[str] = []

    @queue.register_job
    @job(debounce_for=1, tries=1)
    async def flaky(note: str) -> None:
        seen.append(note)
        if len(seen) == 1:
            raise RuntimeError("boom")

    async def drain() -> None:
        clock.travel(timedelta(seconds=1))
        await Worker(queue, stop_when_empty=True, log_jobs=False).run()

    await queue.dispatch(flaky(note="a"))
    await drain()
    await queue.dispatch(flaky(note="b"))
    await drain()
    failed = await driver.failed_jobs()
    await queue.retry_failed(str(failed[0]["uuid"]))
    await drain()
    assert seen == ["a", "b", "a"]


async def test_sync_queue_and_dispatch_sync_run_every_job_at_once() -> None:
    runs.clear()
    queue = QueueManager()
    assert isinstance(queue.use(), SyncDriver)
    queue.register_job(Reindex)
    await queue.dispatch(Reindex(1, "a"))
    await queue.bulk([Reindex(1, "b"), Reindex(1, "c")])
    await queue.dispatch_sync(Reindex(1, "d"))
    assert runs == ["1:a", "1:b", "1:c", "1:d"]


async def test_fake_records_debounced_jobs_without_a_cache() -> None:
    queue = QueueManager({"q": MemoryDriver()}, default="q")
    queue.register_job(Reindex)
    with QueueFake(queue) as fake:
        await queue.dispatch(Reindex(1, "a"))
        fake.assert_pushed(Reindex)


async def test_shared_queue_needs_a_shared_cache(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'q.db'}")))
    cache = CacheManager({"default": MemoryStore()})
    queue = QueueManager({"q": DatabaseDriver(db)}, default="q", cache=cache)
    queue.register_job(Reindex)
    try:
        with pytest.raises(QueueError, match="Debounced jobs on shared queues"):
            await queue.dispatch(Reindex(1, "a"))
    finally:
        await db.close()

    env = read_testing_env({"QUEUE_DRIVER": "database", "CACHE_DRIVER": "memory"})
    with pytest.raises(StartupError, match="Debounced job"):
        App(Options(env=env, jobs=(Reindex,)))


def test_option_validation() -> None:
    for bad in (0, -1, float("inf"), True, "5"):
        with pytest.raises(ValueError, match="debounce_for"):
            job(debounce_for=bad)(type("J", (), {}))  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="max_wait"):
        job(debounce_for=1, max_wait=0)(type("J", (), {}))
    with pytest.raises(ValueError, match="both unique and debounced"):
        job(debounce_for=1, unique=True)(type("J", (), {}))
    with pytest.raises(ValueError, match="both unique and debounced"):

        @job(debounce_for=1, unique=True)
        async def fn() -> None: ...


@job
@dataclass(slots=True)
class _Unrelated:
    """``max_wait`` is this job's own data, not the queue option."""

    max_wait: str = "tomorrow"

    async def handle(self) -> None: ...


async def test_max_wait_field_without_debounce_is_left_alone() -> None:
    queue = QueueManager({"q": MemoryDriver()}, default="q")
    queue.register_job(_Unrelated)
    envelope = await queue.dispatch(_Unrelated())
    assert envelope is not None
    assert envelope.payload == {"max_wait": "tomorrow"}
    assert envelope.debounce_key is None
