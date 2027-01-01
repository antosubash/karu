"""Comprehensive tests for Phase 5a Slice 5a-2: karu.queue and QueueFake."""

from __future__ import annotations

import asyncio
import math
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from console_helpers import console_ctx

from karu import Options
from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu._internal.scope import enter_unit, get_hidden_log_attrs, set_hidden_log_attrs
from karu.cache import CacheManager, MemoryStore
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.event import Dispatcher
from karu.queue import (
    DEFAULT_UNIQUE_FOR_SECONDS,
    DatabaseBatchStore,
    DatabaseDriver,
    DiscardDriver,
    JobEnvelope,
    JobFailed,
    JobProcessed,
    JobProcessing,
    JobRegistry,
    JobReleasedError,
    JobTimeoutError,
    MakeJobCommand,
    MemoryBatchStore,
    MemoryDriver,
    QueueClearCommand,
    QueueError,
    QueueFailedCommand,
    QueueFlushCommand,
    QueueForgetCommand,
    QueueManager,
    QueueRetryCommand,
    QueueWorkCommand,
    RateLimited,
    RedisDriver,
    SyncDriver,
    UnknownJobError,
    WithoutOverlapping,
    Worker,
    create_queue_tables,
    escape_redis_glob,
    job,
    validate_unique_for,
)
from karu.redis import Connections
from karu.schema import Schema
from karu.testing import QueueFake
from karu.testing.services import require_postgres, require_redis


@dataclass(slots=True)
class _AppStub:
    queue: QueueManager
    env: Any = None
    cache: Any = None
    options: Options = field(default_factory=Options)


async def _exercise_driver_contract(driver: Any, clock: FrozenClock, *, conn_name: str) -> None:
    await driver.clear("default")
    await driver.clear("emails")
    await driver.flush_failed()

    assert await driver.size("default") == 0
    assert await driver.pop(("default",)) is None

    # Push & pop FIFO
    env1 = JobEnvelope(id=uuid.uuid4().hex, job_name="job.a", payload={"n": 1}, queue="default")
    env2 = JobEnvelope(id=uuid.uuid4().hex, job_name="job.a", payload={"n": 2}, queue="default")
    await driver.push(env1)
    await driver.push(env2)
    assert await driver.size("default") == 2

    popped1 = await driver.pop(("default",))
    assert popped1 is not None
    rid1, got1 = popped1
    assert got1.payload == {"n": 1}
    assert got1.attempts == 1
    await driver.ack(rid1)

    # Clear one queue does NOT affect another queue
    other = JobEnvelope(id=uuid.uuid4().hex, job_name="job.b", payload={"k": "v"}, queue="emails")
    await driver.push(other)
    assert await driver.size("emails") == 1
    await driver.clear("default")
    assert await driver.size("default") == 0
    assert await driver.size("emails") == 1

    popped_other = await driver.pop(("emails",))
    assert popped_other is not None
    await driver.ack(popped_other[0])

    # Bulk push
    b1 = JobEnvelope(id=uuid.uuid4().hex, job_name="job.bulk", payload={"i": 0}, queue="default")
    b2 = JobEnvelope(id=uuid.uuid4().hex, job_name="job.bulk", payload={"i": 1}, queue="default")
    await driver.bulk([b1, b2])
    assert await driver.size("default") == 2
    for _ in range(2):
        item = await driver.pop(("default",))
        assert item is not None
        await driver.ack(item[0])

    # Delayed job with FrozenClock
    now = clock.now().timestamp()
    delayed = JobEnvelope(
        id=uuid.uuid4().hex,
        job_name="job.delayed",
        payload={"ok": True},
        queue="default",
        available_at=now + 30.0,
        created_at=now,
    )
    await driver.push(delayed)
    assert await driver.size("default") == 1
    assert await driver.pop(("default",)) is None
    clock.travel(timedelta(seconds=31))
    due = await driver.pop(("default",))
    assert due is not None
    assert due[1].payload == {"ok": True}

    # Reservation reclaim after retry_after
    assert await driver.pop(("default",)) is None
    clock.travel(timedelta(seconds=95))
    reclaimed = await driver.pop(("default",))
    assert reclaimed is not None
    assert reclaimed[1].attempts == 2

    # Release with delay
    await driver.release(reclaimed[0], reclaimed[1], delay=10.0)
    assert await driver.pop(("default",)) is None
    clock.travel(timedelta(seconds=11))
    again = await driver.pop(("default",))
    assert again is not None
    assert again[1].attempts == 3

    # Fail -> find -> forget -> flush
    fail_uuid = await driver.fail(again[0], again[1], RuntimeError("boom"), connection=conn_name)
    assert await driver.size("default") == 0
    found = await driver.find_failed(fail_uuid)
    assert found is not None
    assert found["uuid"] == fail_uuid
    assert found["connection"] == conn_name
    assert "boom" in found["exception"]
    assert len(await driver.failed_jobs()) == 1
    assert await driver.forget_failed(fail_uuid)
    assert not await driver.forget_failed(fail_uuid)
    assert await driver.find_failed(fail_uuid) is None

    # Flush multiple failed
    await driver.push(env1)
    p = await driver.pop(("default",))
    assert p is not None
    await driver.fail(p[0], p[1], ValueError("bad"), connection=conn_name)
    assert await driver.flush_failed() == 1
    assert await driver.failed_jobs() == []


async def test_memory_driver_contract() -> None:
    clock = FrozenClock(datetime(2026, 5, 1, tzinfo=UTC))
    await _exercise_driver_contract(MemoryDriver(clock=clock), clock, conn_name="memory")


async def test_sqlite_database_driver_contract() -> None:
    clock = FrozenClock(datetime(2026, 5, 1, tzinfo=UTC))
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await create_queue_tables(Schema(db))
        driver = DatabaseDriver(db, clock=clock)
        await _exercise_driver_contract(driver, clock, conn_name="database")
    finally:
        await db.close()


async def test_postgres_database_driver_contract_and_batches() -> None:
    pg_url = require_postgres()
    clock = FrozenClock(datetime(2026, 5, 1, tzinfo=UTC))
    schema_name = f"karu_t_{uuid.uuid4().hex[:12]}"
    admin_db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    await admin_db.exec(f'CREATE SCHEMA "{schema_name}"')
    pg_db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    try:
        from sqlalchemy import event

        @event.listens_for(pg_db.primary_engine.sync_engine, "connect")
        def _set_search_path(dbapi_conn: Any, _rec: Any) -> None:
            cur = dbapi_conn.cursor()
            cur.execute(f'SET search_path TO "{schema_name}"')
            cur.close()
            dbapi_conn.commit()

        await create_queue_tables(Schema(pg_db))
        driver = DatabaseDriver(pg_db, clock=clock)
        await _exercise_driver_contract(driver, clock, conn_name="database")

        # Exercise DatabaseBatchStore on live PostgreSQL
        store = DatabaseBatchStore(pg_db, clock=clock)
        mgr = QueueManager(
            drivers={"database": driver}, default="database", batches=store, clock=clock
        )
        seen: list[int] = []

        @mgr.register_job
        @dataclass
        class PgWorkJob:
            n: int

            async def handle(self) -> None:
                seen.append(self.n)

        then_called = False
        finally_called = False

        def _then(_b: Any) -> None:
            nonlocal then_called
            then_called = True

        def _finally(_b: Any) -> None:
            nonlocal finally_called
            finally_called = True

        mgr.register_callback(_then)
        mgr.register_callback(_finally)
        batch = (
            await mgr.batch([PgWorkJob(1), PgWorkJob(2)], name="pg-batch")
            .then(_then)
            .finally_(_finally)
            .dispatch()
        )
        processed = await Worker(
            mgr, queues=("default",), concurrency=2, once=False, max_jobs=2
        ).run()
        assert processed == 2
        assert sorted(seen) == [1, 2]
        assert then_called and finally_called
        done_batch = await store.find(batch.id)
        assert done_batch is not None
        assert done_batch.finished()
        assert done_batch.progress() == 100.0
    finally:
        await pg_db.close()
        await admin_db.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        await admin_db.close()


async def test_redis_driver_contract_and_glob_escaping() -> None:
    redis_url = require_redis()
    clock = FrozenClock(datetime(2026, 5, 1, tzinfo=UTC))
    prefix = f"karu_q_t_{uuid.uuid4().hex[:10]}:"
    special_prefix = f"karu_q_t_{uuid.uuid4().hex[:8]}_[a]*?:"
    conns = Connections({"default": redis_url})
    client = conns.from_()
    try:
        driver = RedisDriver(client, prefix=prefix, clock=clock)
        await _exercise_driver_contract(driver, clock, conn_name="redis")

        # Glob metacharacters in prefix must be escaped properly
        assert escape_redis_glob("a\\b*c?d[e]") == "a\\\\b\\*c\\?d\\[e\\]"
        special_drv = RedisDriver(client, prefix=special_prefix, clock=clock)
        env = JobEnvelope(id=uuid.uuid4().hex, job_name="job.esc", payload={"x": 1})
        await special_drv.push(env)
        keys = await special_drv.scan_keys()
        assert len(keys) >= 2
        assert all(
            (k.decode("utf-8") if isinstance(k, bytes) else k).startswith(special_prefix)
            for k in keys
        )
    finally:
        for p in (prefix, special_prefix):
            pattern = f"{escape_redis_glob(p)}*"
            keys = [k async for k in client.scan_iter(match=pattern, count=200)]
            if keys:
                await client.delete(*keys)
        await conns.close()


async def test_sync_and_discard_drivers_and_decorator() -> None:
    calls: list[str] = []
    mgr = QueueManager()

    @mgr.register_job
    @job(queue="fast", tries=2)
    async def greet_job(who: str) -> str:
        calls.append(who)
        return f"hi {who}"

    await mgr.dispatch(greet_job(who="karu"))
    assert calls == ["karu"]

    res = await mgr.dispatch_sync(greet_job(who="sync"))
    assert res == "hi sync"
    assert calls == ["karu", "sync"]

    discard = DiscardDriver()
    mgr.register_driver("discard", discard)
    await mgr.dispatch(greet_job(who="dropped"), connection="discard")
    assert calls == ["karu", "sync"]
    assert await discard.size() == 0
    assert await discard.pop(("fast",)) is None

    # SyncDriver pop/size/clear contract
    sync_drv = SyncDriver(mgr)
    assert await sync_drv.pop(("default",)) is None
    assert await sync_drv.size() == 0
    assert await sync_drv.clear() == 0


async def test_registry_allowlist_and_secret_refusal() -> None:
    reg = JobRegistry()

    @dataclass
    class SecretJob:
        token: SecretStr

        async def handle(self) -> None:
            return None

    reg.register(SecretJob, name="secret.job")
    with pytest.raises(ValueError, match="already registered"):
        reg.register(SecretJob, name="secret.job")

    with pytest.raises(UnknownJobError):
        reg.resolve("evil.os.system")

    with pytest.raises(UnknownJobError):
        reg.deserialize("evil.os.system", {"cmd": "id"})

    with pytest.raises(TypeError, match="mask a secret"):
        reg.serialize(SecretJob(token=SecretStr("super-secret")))


async def test_retries_backoff_timeout_unknown_fail_closed_and_events() -> None:
    clock = FrozenClock(datetime(2026, 6, 1, tzinfo=UTC))
    drv = MemoryDriver(clock=clock)
    events = Dispatcher()
    seen_events: list[Any] = []

    async def _rec(ev: Any) -> None:
        seen_events.append(ev)

    events.listen(JobProcessing, _rec)
    events.listen(JobProcessed, _rec)
    events.listen(JobFailed, _rec)

    mgr = QueueManager(drivers={"memory": drv}, default="memory", events=events, clock=clock)
    attempts: list[int] = []

    @mgr.register_job
    @dataclass
    class FlakyJob:
        fail_until: int
        tries: int = 3
        backoff: tuple[float, ...] = (5.0, 15.0)

        async def handle(self) -> None:
            attempts.append(len(attempts) + 1)
            if len(attempts) < self.fail_until:
                raise RuntimeError(f"fail #{len(attempts)}")

    # Succeeds on 3rd try with backoff
    await mgr.dispatch(FlakyJob(fail_until=3))
    worker = Worker(mgr, queues=("default",), once=True)
    assert await worker.run() == 1
    assert await worker.run() == 0  # delayed 5s
    clock.travel(timedelta(seconds=6))
    assert await worker.run() == 1
    assert await worker.run() == 0  # delayed 15s
    clock.travel(timedelta(seconds=16))
    assert await worker.run() == 1
    assert len(attempts) == 3
    assert await drv.failed_jobs() == []

    # Exhausts tries -> failed_jobs -> retry_failed
    attempts.clear()
    await mgr.dispatch(FlakyJob(fail_until=99, tries=2, backoff=(1.0,)))
    assert await worker.run() == 1
    clock.travel(timedelta(seconds=2))
    assert await worker.run() == 1
    failed = await drv.failed_jobs()
    assert len(failed) == 1
    failed_events = [ev for ev in seen_events if isinstance(ev, JobFailed)]
    processed_events = [ev for ev in seen_events if isinstance(ev, JobProcessed)]
    assert failed_events
    assert processed_events
    assert all(isinstance(ev.duration_ms, float) and ev.duration_ms >= 0.0 for ev in failed_events)
    assert all(
        isinstance(ev.duration_ms, float) and ev.duration_ms >= 0.0 for ev in processed_events
    )

    await mgr.retry_failed(failed[0]["uuid"])
    assert await drv.failed_jobs() == []
    assert await drv.size("default") == 1

    # Timeout -> JobTimeoutError
    await drv.clear("default")

    @mgr.register_job
    @dataclass
    class SlowJob:
        tries: int = 1
        timeout: float = 0.05

        async def handle(self) -> None:
            await asyncio.sleep(1.0)

    await mgr.dispatch(SlowJob())
    assert await worker.run() == 1
    timeout_failed = await drv.failed_jobs()
    assert len(timeout_failed) == 1
    assert "JobTimeoutError" in timeout_failed[0]["exception"]
    timeout_events = [
        ev
        for ev in seen_events
        if isinstance(ev, JobFailed) and isinstance(ev.err, JobTimeoutError)
    ]
    assert timeout_events
    assert timeout_events[-1].duration_ms is not None
    assert timeout_events[-1].duration_ms >= 40.0

    # A job that no worker knows never runs, and ends up in the failed jobs
    await drv.flush_failed()
    unknown_env = JobEnvelope(
        id=uuid.uuid4().hex,
        job_name="unregistered.exploit",
        payload={},
        max_tries=10,
    )
    await drv.push(unknown_env)
    assert await worker.run() == 1
    assert await drv.failed_jobs() == []  # it waits for a worker with newer code
    clock.travel(timedelta(minutes=10))
    assert await worker.run() == 1
    assert await drv.size("default") == 0
    unknown_failed = await drv.failed_jobs()
    assert len(unknown_failed) == 1
    assert "UnknownJobError" in unknown_failed[0]["exception"]


async def test_hidden_log_attrs_and_after_commit() -> None:
    drv = MemoryDriver()
    mgr = QueueManager(drivers={"memory": drv}, default="memory")
    captured: list[tuple[tuple[str, Any], ...]] = []

    @mgr.register_job
    @dataclass
    class AuditJob:
        action: str

        async def handle(self) -> None:
            captured.append(get_hidden_log_attrs())

    async with enter_unit(None):
        set_hidden_log_attrs((("tenant_id", "acme"), ("request_id", "req-99")))
        await mgr.dispatch(AuditJob(action="export"))

    assert await Worker(mgr, once=True).run() == 1
    assert captured == [(("tenant_id", "acme"), ("request_id", "req-99"))]

    # after_commit deferral: rollback discards, commit pushes
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        with pytest.raises(RuntimeError, match="rollback"):
            async with db.transaction():
                await mgr.dispatch(AuditJob(action="rolled-back"))
                assert await drv.size("default") == 0
                raise RuntimeError("rollback")
        assert await drv.size("default") == 0

        async with db.transaction():
            await mgr.dispatch(AuditJob(action="committed"))
            assert await drv.size("default") == 0
        assert await drv.size("default") == 1
    finally:
        await db.close()


async def test_unique_jobs_bounded_ttl_and_lock_release() -> None:
    assert DEFAULT_UNIQUE_FOR_SECONDS == 3600.0
    for bad in (0, -1, math.inf, -math.inf, math.nan, True):
        with pytest.raises(ValueError):
            validate_unique_for(bad)  # type: ignore[arg-type]

    clock = FrozenClock(datetime(2026, 7, 1, tzinfo=UTC))
    cache = CacheManager({"default": MemoryStore(clock=clock)}, clock=clock)
    drv = MemoryDriver(clock=clock)
    mgr = QueueManager(drivers={"memory": drv}, default="memory", cache=cache, clock=clock)
    runs: list[str] = []

    @mgr.register_job
    @dataclass
    class UniqueReportJob:
        report_id: str
        should_fail: bool = False
        unique: bool = True
        unique_for: float = 60.0
        tries: int = 1

        def unique_id(self) -> str:
            return f"report:{self.report_id}"

        async def handle(self) -> None:
            runs.append(self.report_id)
            if self.should_fail:
                raise RuntimeError("boom")

    first = await mgr.dispatch(UniqueReportJob("r1"))
    dup = await mgr.dispatch(UniqueReportJob("r1"))
    assert first is not None
    assert dup is None
    assert await drv.size("default") == 1

    # Completing releases the lock so the same job can be dispatched again
    assert await Worker(mgr, once=True).run() == 1
    assert runs == ["r1"]
    again = await mgr.dispatch(UniqueReportJob("r1", should_fail=True))
    assert again is not None

    # Terminal failure also releases the lock
    assert await Worker(mgr, once=True).run() == 1
    third = await mgr.dispatch(UniqueReportJob("r1"))
    assert third is not None

    # Missing cache raises QueueError
    no_cache_mgr = QueueManager(drivers={"memory": MemoryDriver()}, default="memory")
    no_cache_mgr.register_job(UniqueReportJob)
    with pytest.raises(QueueError):
        await no_cache_mgr.dispatch(UniqueReportJob("r2"))


async def test_chain_success_and_failure_stop() -> None:
    drv = MemoryDriver()
    mgr = QueueManager(drivers={"memory": drv}, default="memory")
    order: list[str] = []
    caught: list[str] = []

    @mgr.register_job
    @dataclass
    class StepJob:
        label: str
        fail: bool = False
        tries: int = 1

        async def handle(self) -> None:
            order.append(self.label)
            if self.fail:
                raise RuntimeError(f"failed at {self.label}")

    await mgr.chain([StepJob("s1"), StepJob("s2"), StepJob("s3")]).dispatch()
    worker = Worker(mgr, max_jobs=5, once=False)
    for _ in range(3):
        await Worker(mgr, once=True).run()
    assert order == ["s1", "s2", "s3"]
    assert worker is not None

    order.clear()
    on_catch = mgr.register_callback(
        lambda env, err: caught.append(f"{env.payload['label']}:{err}"), name="chain.catch"
    )
    await (
        mgr.chain([StepJob("a"), StepJob("b", fail=True), StepJob("c")]).catch(on_catch).dispatch()
    )
    for _ in range(3):
        await Worker(mgr, once=True).run()
    assert order == ["a", "b"]
    assert caught == ["b:failed at b"]


async def test_batch_allow_failures_and_cancel() -> None:
    drv = MemoryDriver()
    store = MemoryBatchStore()
    mgr = QueueManager(drivers={"memory": drv}, default="memory", batches=store)
    ran: list[str] = []
    hooks: list[str] = []

    @mgr.register_job
    @dataclass
    class BatchItem:
        label: str
        fail: bool = False
        tries: int = 1

        async def handle(self) -> None:
            ran.append(self.label)
            if self.fail:
                raise RuntimeError("item failed")

    on_catch = mgr.register_callback(lambda _b: hooks.append("catch"), name="b.catch")
    on_finally = mgr.register_callback(lambda _b: hooks.append("finally"), name="b.finally")

    # allow_failures=False cancels remaining jobs after first failure
    b1 = (
        await mgr.batch([BatchItem("x1", fail=True), BatchItem("x2")], name="strict")
        .catch(on_catch)
        .finally_(on_finally)
        .dispatch()
    )
    await Worker(mgr, once=True).run()
    await Worker(mgr, once=True).run()
    assert ran == ["x1"]
    assert hooks == ["catch", "finally"]
    b1_done = await store.find(b1.id)
    assert b1_done is not None and b1_done.cancelled() and b1_done.has_failures()
    assert b1_done.finished() and b1_done.pending_jobs == 0

    # allow_failures=True runs remaining jobs
    ran.clear()
    hooks.clear()
    b2 = (
        await mgr.batch([BatchItem("y1", fail=True), BatchItem("y2")], name="lenient")
        .allow_failures()
        .catch(on_catch)
        .finally_(on_finally)
        .dispatch()
    )
    await Worker(mgr, once=True).run()
    await Worker(mgr, once=True).run()
    assert ran == ["y1", "y2"]
    assert hooks == ["catch", "finally"]
    b2_done = await store.find(b2.id)
    assert b2_done is not None and b2_done.finished() and not b2_done.cancelled()


async def test_worker_concurrency_and_graceful_shutdown() -> None:
    drv = MemoryDriver()
    mgr = QueueManager(drivers={"memory": drv}, default="memory")
    started = asyncio.Event()
    release = asyncio.Event()
    finished: list[int] = []

    @mgr.register_job
    @dataclass
    class SlowDrainJob:
        n: int

        async def handle(self) -> None:
            started.set()
            await release.wait()
            finished.append(self.n)

    await mgr.bulk([SlowDrainJob(1), SlowDrainJob(2)])
    stop_event = asyncio.Event()
    worker = Worker(mgr, concurrency=2, stop_event=stop_event, min_sleep=0.005)
    task = asyncio.create_task(worker.run())
    await started.wait()
    stop_event.set()
    await asyncio.sleep(0.02)
    assert not task.done()
    release.set()
    count = await task
    assert count >= 1
    assert 1 in finished


async def test_middleware_without_overlapping_and_rate_limited() -> None:
    clock = FrozenClock(datetime(2026, 8, 1, tzinfo=UTC))
    cache = CacheManager({"default": MemoryStore(clock=clock)}, clock=clock)
    env = JobEnvelope(id="e1", job_name="j", payload={})

    mw_overlap = WithoutOverlapping(lambda _j, _e: "k", cache=cache, release_delay=3.0)
    held = cache.lock("karu:q:overlap:k", seconds=30.0)
    assert await held.acquire()
    with pytest.raises(JobReleasedError) as rel_info:
        await mw_overlap.handle(object(), env, lambda: asyncio.sleep(0))
    assert rel_info.value.delay == 3.0

    mw_skip = WithoutOverlapping(lambda _j, _e: "k", cache=cache, dont_release=True)
    assert await mw_skip.handle(object(), env, lambda: asyncio.sleep(0)) is None
    await held.release()

    mw_rate = RateLimited(lambda _j, _e: "r", max_attempts=2, decay_seconds=60.0, cache=cache)
    calls = 0

    async def _next() -> str:
        nonlocal calls
        calls += 1
        return "ok"

    assert await mw_rate.handle(object(), env, _next) == "ok"
    assert await mw_rate.handle(object(), env, _next) == "ok"
    with pytest.raises(JobReleasedError):
        await mw_rate.handle(object(), env, _next)
    assert calls == 2


async def test_queue_fake_assertions_and_restore() -> None:
    drv = MemoryDriver()
    mgr = QueueManager(drivers={"memory": drv}, default="memory")

    @mgr.register_job
    @dataclass
    class AlphaJob:
        x: int
        queue: str = "alpha"

        async def handle(self) -> None:
            return None

    @mgr.register_job
    @dataclass
    class BetaJob:
        y: str

        async def handle(self) -> None:
            return None

    with QueueFake(mgr) as fake:
        fake.assert_nothing_pushed()
        await mgr.dispatch(AlphaJob(1))
        await mgr.dispatch(AlphaJob(2))
        await mgr.chain([AlphaJob(3), BetaJob("end")]).dispatch()
        await mgr.batch([BetaJob("b1"), BetaJob("b2")], name="b").dispatch()

        fake.assert_pushed(AlphaJob)
        fake.assert_pushed(AlphaJob, lambda j: j.x == 2)
        fake.assert_pushed_times(AlphaJob, 2)
        fake.assert_pushed_on("alpha", AlphaJob)
        fake.assert_not_pushed(BetaJob)
        fake.assert_chained([AlphaJob, BetaJob])
        fake.assert_batched(lambda b: b.name == "b")
        fake.assert_batched_job(BetaJob, lambda j: j.y == "b2")
        fake.assert_batched_job_times(BetaJob, 2)
        assert await drv.size("alpha") == 0

    # Interceptor cleanly restored on exit
    assert mgr.interceptor is None
    await mgr.dispatch(AlphaJob(99))
    assert await drv.size("alpha") == 1


async def test_cli_commands_and_make_job(tmp_path: Path) -> None:
    drv = MemoryDriver()
    mgr = QueueManager(drivers={"memory": drv}, default="memory")
    ran: list[str] = []

    @mgr.register_job
    @dataclass
    class CliJob:
        msg: str
        tries: int = 1

        async def handle(self) -> None:
            if self.msg == "fail":
                raise RuntimeError("cli fail")
            ran.append(self.msg)

    app = _AppStub(queue=mgr)

    # queue:work --once
    await mgr.dispatch(CliJob("hello"))
    ctx, buf = console_ctx(app, ("--once", "--queue=default"), command=QueueWorkCommand())
    assert await QueueWorkCommand().handle(ctx) == 0
    assert ran == ["hello"]
    assert "Processed 1 job(s)." in buf.getvalue()

    # queue:failed -> queue:retry -> queue:forget -> queue:flush
    await mgr.dispatch(CliJob("fail"))
    ctx, _ = console_ctx(app, ("--once",), command=QueueWorkCommand())
    await QueueWorkCommand().handle(ctx)
    ctx_f, buf_f = console_ctx(app, command=QueueFailedCommand())
    assert await QueueFailedCommand().handle(ctx_f) == 0
    failed = await drv.failed_jobs()
    assert len(failed) == 1
    assert failed[0]["uuid"] in buf_f.getvalue()

    ctx_r, _ = console_ctx(app, (failed[0]["uuid"],), command=QueueRetryCommand())
    assert await QueueRetryCommand().handle(ctx_r) == 0
    assert await drv.failed_jobs() == []
    assert await drv.size("default") == 1

    # Re-fail and forget
    ctx_w2, _ = console_ctx(app, ("--once",), command=QueueWorkCommand())
    await QueueWorkCommand().handle(ctx_w2)
    failed2 = await drv.failed_jobs()
    ctx_fg, _ = console_ctx(app, (failed2[0]["uuid"],), command=QueueForgetCommand())
    assert await QueueForgetCommand().handle(ctx_fg) == 0
    assert await drv.failed_jobs() == []

    # Re-fail and flush
    await mgr.dispatch(CliJob("fail"))
    await QueueWorkCommand().handle(console_ctx(app, ("--once",), command=QueueWorkCommand())[0])
    ctx_fl, buf_fl = console_ctx(app, command=QueueFlushCommand())
    assert await QueueFlushCommand().handle(ctx_fl) == 0
    assert "Flushed 1 failed job(s)." in buf_fl.getvalue()

    # queue:clear production guard
    await mgr.dispatch(CliJob("keep"))
    ctx_prod, _ = console_ctx(
        app, env_name="production", input_fn=lambda _p: "n", command=QueueClearCommand()
    )
    assert await QueueClearCommand().handle(ctx_prod) == 1
    assert await drv.size("default") == 1

    ctx_force, _ = console_ctx(app, env_name="production", force=True, command=QueueClearCommand())
    assert await QueueClearCommand().handle(ctx_force) == 0
    assert await drv.size("default") == 0

    # make:job validation & generation
    bad_ctx, _ = console_ctx(app, ("../EvilJob", "--dir", str(tmp_path)), command=MakeJobCommand())
    assert await MakeJobCommand().handle(bad_ctx) == 1
    ok_ctx, ok_buf = console_ctx(
        app, ("SendWelcomeEmail", "--dir", str(tmp_path)), command=MakeJobCommand()
    )
    assert await MakeJobCommand().handle(ok_ctx) == 0
    out = ok_buf.getvalue()
    assert "Created " in out
    assert "Options(jobs=(SendWelcomeEmail,))" in out
    generated = tmp_path / "send_welcome_email.py"
    assert generated.is_file()
    content = generated.read_text(encoding="utf-8")
    assert "class SendWelcomeEmail:" in content
    assert "@job" in content


async def test_job_processed_duration_excludes_post_settlement_work() -> None:
    events = Dispatcher()
    processed: list[JobProcessed] = []
    failed: list[JobFailed] = []

    async def _on_processed(ev: JobProcessed) -> None:
        processed.append(ev)

    async def _on_failed(ev: JobFailed) -> None:
        await asyncio.sleep(0.03)
        failed.append(ev)

    events.listen(JobProcessed, _on_processed)
    events.listen(JobFailed, _on_failed)

    mgr = QueueManager(default="sync", events=events)
    mgr.register_driver("sync", SyncDriver(mgr))

    @mgr.register_job
    @dataclass
    class FastStep:
        async def handle(self) -> None:
            return None

    @mgr.register_job
    @dataclass
    class SlowStep:
        async def handle(self) -> None:
            await asyncio.sleep(0.06)

    @mgr.register_job
    @dataclass
    class FailingStep:
        tries: int = 1

        async def handle(self) -> None:
            raise RuntimeError("boom")

    await mgr.chain([FastStep(), SlowStep()]).dispatch()
    by_cls = {type(ev.job): ev for ev in processed}
    fast_ev = by_cls[FastStep]
    slow_ev = by_cls[SlowStep]
    assert fast_ev.duration_ms is not None and fast_ev.duration_ms < 40.0
    assert slow_ev.duration_ms is not None and slow_ev.duration_ms >= 50.0

    processed.clear()
    with pytest.raises(RuntimeError, match="boom"):
        await mgr.dispatch(FailingStep())
    assert len(failed) == 1
    assert len(processed) == 1
    assert failed[0].duration_ms is not None
    assert processed[0].duration_ms == failed[0].duration_ms
