"""Regression tests covering all 17 Phase 5a Codex review findings."""

from __future__ import annotations

import asyncio
import signal
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from console_helpers import console_ctx

from karu import App, Options, StartupError
from karu import queue as queue_mod
from karu._internal.clock import FrozenClock
from karu._internal.json import SecretStr
from karu._internal.scope import enter_unit
from karu.cache import CacheManager, MemoryStore
from karu.config import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.db.tx_context import _db_tx_map
from karu.event import Dispatcher, ListenerRegistration
from karu.queue import (
    DatabaseBatchStore,
    DatabaseDriver,
    JobEnvelope,
    JobFailed,
    JobProcessed,
    MemoryDriver,
    QueueError,
    QueueManager,
    QueueWorkCommand,
    RedisDriver,
    UnknownJobError,
    Worker,
    create_queue_tables,
    escape_redis_glob,
    job,
    job_name_of,
)
from karu.redis import Connections
from karu.schedule import Schedule
from karu.schedule import _helpers as sched_helpers
from karu.task import go as task_go
from karu.testing.services import require_postgres, require_redis


@dataclass(frozen=True, slots=True)
class _RegEvent:
    value: int


@dataclass(slots=True)
class _AppStub:
    queue: QueueManager
    stop_event: asyncio.Event
    options: Options = field(default_factory=Options)


async def test_listener_registration_preserves_queued_metadata() -> None:
    handled: list[int] = []

    async def on_ev(ev: _RegEvent) -> None:
        handled.append(ev.value)

    reg = ListenerRegistration(
        event_type=_RegEvent,
        handler=on_ev,
        after_commit=True,
        queued=True,
        queue="events",
        name="reg.on_ev",
    )
    app = App(Options(env=read_testing_env({"QUEUE_DRIVER": "memory"}), listeners=(reg,)))
    async with app:
        await app.events.dispatch(_RegEvent(value=99))
        assert handled == []
        assert await app.queue.use("memory").size("events") == 1
        assert (
            await Worker(app.queue, queues=("events",), connection="memory", once=True).run() == 1
        )
        assert handled == [99]


async def test_shared_queue_rejects_local_unique_cache_and_batches() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await create_queue_tables(schema_of(db))
        drv = DatabaseDriver(db)
        cache = CacheManager({"default": MemoryStore()})
        mgr = QueueManager(drivers={"database": drv}, default="database", cache=cache)

        @mgr.register_job
        @dataclass
        class PlainJob:
            x: int

            async def handle(self) -> None:
                return None

        @mgr.register_job
        @dataclass
        class UniqueJob:
            x: int
            unique: bool = True
            unique_for: float = 30.0

            async def handle(self) -> None:
                return None

        # Non-unique job works on shared queue even with MemoryStore cache
        assert await mgr.dispatch(PlainJob(1)) is not None
        # Unique job must fail loudly unless explicitly opted in
        with pytest.raises(QueueError, match="shared cache store"):
            await mgr.dispatch(UniqueJob(1))
        # Batch with MemoryBatchStore on shared queue must fail loudly
        with pytest.raises(QueueError, match="shared BatchRepository"):
            await mgr.batch([PlainJob(2)], name="bad").dispatch()
        # Explicit opt-in allows local cache for unique jobs in tests
        opted = QueueManager(
            drivers={"database": drv},
            default="database",
            cache=cache,
            allow_local_cache_for_unique=True,
        )
        opted.register_job(UniqueJob)
        assert await opted.dispatch(UniqueJob(2)) is not None
    finally:
        await db.close()


def schema_of(db: Any) -> Any:
    from karu.schema import Schema

    return Schema(db)


async def test_mixed_bulk_and_batch_after_commit() -> None:
    drv = MemoryDriver()
    mgr = QueueManager(drivers={"memory": drv}, default="memory")

    @mgr.register_job
    @dataclass
    class ImmJob:
        x: int
        after_commit: bool = False

        async def handle(self) -> None:
            return None

    @mgr.register_job
    @dataclass
    class DefJob:
        x: int
        after_commit: bool = True

        async def handle(self) -> None:
            return None

    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        # Rollback: immediate job pushed, deferred job discarded
        with pytest.raises(RuntimeError, match="abort"):
            async with db.transaction():
                pushed = await mgr.bulk([ImmJob(1), DefJob(2)])
                assert len(pushed) == 1
                assert await drv.size("default") == 1
                raise RuntimeError("abort")
        assert await drv.size("default") == 1

        # Commit: immediate pushed inside tx, deferred pushed on commit
        async with db.transaction():
            pushed2 = await mgr.bulk([ImmJob(3), DefJob(4)])
            assert len(pushed2) == 1
            assert await drv.size("default") == 2
        assert await drv.size("default") == 3

        # Batch defers both batch row creation and job pushes until commit
        await drv.clear("default")
        with pytest.raises(RuntimeError, match="abort-batch"):
            async with db.transaction():
                b_rb = await mgr.batch([DefJob(10), DefJob(11)], name="rb").dispatch()
                assert await mgr.batches.find(b_rb.id) is None
                assert await drv.size("default") == 0
                raise RuntimeError("abort-batch")
        assert await drv.size("default") == 0

        async with db.transaction():
            b_ok = await mgr.batch([DefJob(12), DefJob(13)], name="ok").dispatch()
            assert await mgr.batches.find(b_ok.id) is None
            assert await drv.size("default") == 0
        assert await mgr.batches.find(b_ok.id) is not None
        assert await drv.size("default") == 2
    finally:
        await db.close()


async def test_postgres_stale_receipt_cannot_touch_reclaimed_job() -> None:
    pg_url = require_postgres()
    clock = FrozenClock(datetime(2026, 5, 1, tzinfo=UTC))
    schema_name = f"karu_t_{uuid.uuid4().hex[:12]}"
    admin_db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    await admin_db.exec(f'CREATE SCHEMA "{schema_name}"')
    pg_db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    try:
        from sqlalchemy import event

        @event.listens_for(pg_db.primary_engine.sync_engine, "connect")
        def _set_path(dbapi_conn: Any, _rec: Any) -> None:
            cur = dbapi_conn.cursor()
            cur.execute(f'SET search_path TO "{schema_name}"')
            cur.close()
            dbapi_conn.commit()

        await create_queue_tables(schema_of(pg_db))
        drv = DatabaseDriver(pg_db, retry_after=10.0, clock=clock)
        await drv.push(JobEnvelope(id="pg-stale-1", job_name="j", payload={"v": 1}))

        pop1 = await drv.pop(("default",))
        assert pop1 is not None
        stale_receipt, stale_env = pop1

        clock.travel(timedelta(seconds=15))
        pop2 = await drv.pop(("default",))
        assert pop2 is not None
        fresh_receipt, fresh_env = pop2
        assert fresh_receipt != stale_receipt
        assert fresh_env.attempts == 2

        # Stale worker ack/release/fail must all be no-ops
        await drv.ack(stale_receipt)
        await drv.release(stale_receipt, stale_env, delay=0.0)
        assert await drv.fail(stale_receipt, stale_env, RuntimeError("stale")) == ""
        assert await drv.failed_jobs() == []
        assert await drv.size("default") == 1

        # Fresh worker can ack cleanly
        await drv.ack(fresh_receipt)
        assert await drv.size("default") == 0
    finally:
        await pg_db.close()
        await admin_db.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        await admin_db.close()


async def test_sqlite_concurrent_atomic_pop(tmp_path: Path) -> None:
    db_file = tmp_path / "queue.sqlite3"
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{db_file}")))
    try:
        await create_queue_tables(schema_of(db))
        drv = DatabaseDriver(db, retry_after=60.0)
        total = 12
        for i in range(total):
            await drv.push(JobEnvelope(id=f"sq-{i}", job_name="j", payload={"i": i}))

        async def _claim_all() -> list[int]:
            got: list[int] = []
            while True:
                item = await drv.pop(("default",))
                if item is None:
                    break
                got.append(int(item[1].payload["i"]))
                await drv.ack(item[0])
            return got

        results = await asyncio.gather(_claim_all(), _claim_all(), _claim_all(), _claim_all())
        claimed = [x for batch in results for x in batch]
        assert sorted(claimed) == list(range(total))
        assert await drv.size("default") == 0
    finally:
        await db.close()


async def test_redis_ownership_json_fidelity_and_atomic_fail() -> None:
    redis_url = require_redis()
    clock = FrozenClock(datetime(2026, 5, 1, tzinfo=UTC))
    prefix = f"karu_q_reg_{uuid.uuid4().hex[:10]}:"
    conns = Connections({"default": redis_url})
    client = conns.from_()
    try:
        drv = RedisDriver(client, prefix=prefix, retry_after=10.0, clock=clock)
        bigint = 9007199254740993  # > 2^53 (Lua double would round this!)
        env = JobEnvelope(
            id="r-fid-1",
            job_name="j.fid",
            payload={"empty": [], "big": bigint, "nested": {"arr": []}},
        )
        await drv.push(env)

        pop1 = await drv.pop(("default",))
        assert pop1 is not None
        stale_receipt, got1 = pop1
        # Finding 6: raw JSON untouched by Lua cjson
        assert got1.payload == {"empty": [], "big": bigint, "nested": {"arr": []}}
        assert got1.attempts == 1

        clock.travel(timedelta(seconds=15))
        pop2 = await drv.pop(("default",))
        assert pop2 is not None
        fresh_receipt, got2 = pop2
        assert fresh_receipt != stale_receipt
        assert got2.attempts == 2
        assert got2.payload == {"empty": [], "big": bigint, "nested": {"arr": []}}

        # Finding 4 & 7: stale ack/release/fail are no-ops and do not write failed hash
        await drv.ack(stale_receipt)
        await drv.release(stale_receipt, got1, delay=0.0)
        assert await drv.fail(stale_receipt, got1, RuntimeError("stale")) == ""
        assert await drv.failed_jobs() == []

        # Atomic fail with fresh receipt removes payload/reserved/owners/attempts and writes failed
        fail_id = await drv.fail(fresh_receipt, got2, RuntimeError("real-fail"))
        assert fail_id
        found = await drv.find_failed(fail_id)
        assert found is not None and "real-fail" in found["exception"]
        assert await client.exists(drv._payload_k("r-fid-1")) == 0
        assert await client.hget(drv._owners_k("default"), "r-fid-1") is None
        assert await client.hget(drv._attempts_k(), "r-fid-1") is None
        assert await client.zscore(drv._reserved_k("default"), "r-fid-1") is None
    finally:
        pattern = f"{escape_redis_glob(prefix)}*"
        keys = [k async for k in client.scan_iter(match=pattern, count=200)]
        if keys:
            await client.delete(*keys)
        await conns.close()


async def test_malformed_registered_job_fails_closed_worker_continues() -> None:
    drv = MemoryDriver()
    events = Dispatcher()
    failed: list[JobFailed] = []
    processed_events: list[JobProcessed] = []
    events.listen(JobFailed, lambda e: failed.append(e))
    events.listen(JobProcessed, lambda e: processed_events.append(e))
    mgr = QueueManager(drivers={"memory": drv}, default="memory", events=events)
    ran: list[int] = []

    @mgr.register_job
    @dataclass
    class StrictJob:
        required_num: int

        async def handle(self) -> None:
            ran.append(self.required_num)

    await drv.push(
        JobEnvelope(
            id="bad-1",
            job_name=job_name_of(StrictJob),
            payload={},  # missing required_num -> TypeError
            max_tries=5,
        )
    )
    await mgr.dispatch(StrictJob(required_num=7))
    count = await Worker(mgr, max_jobs=2, min_sleep=0.005).run()
    assert count == 2
    assert ran == [7]
    assert len(failed) == 1 and isinstance(failed[0].err, TypeError)
    assert len(await drv.failed_jobs()) == 1
    assert any(ev.job is None and isinstance(ev.err, TypeError) for ev in processed_events)


async def test_sync_blocking_handler_times_out_without_freezing_loop() -> None:
    drv = MemoryDriver()
    mgr = QueueManager(drivers={"memory": drv}, default="memory")

    @mgr.register_job
    @job(timeout=0.05, tries=1)
    def blocking_fn() -> None:
        time.sleep(0.4)

    await mgr.dispatch(blocking_fn())
    t0 = time.monotonic()
    assert await Worker(mgr, once=True).run() == 1
    elapsed = time.monotonic() - t0
    assert elapsed < 0.35
    failed = await drv.failed_jobs()
    assert len(failed) == 1
    assert "JobTimeoutError" in failed[0]["exception"]


async def test_queue_work_uses_app_stop_event_and_signal_cleanup() -> None:
    drv = MemoryDriver()
    mgr = QueueManager(drivers={"memory": drv}, default="memory")
    stop_event = asyncio.Event()
    app = _AppStub(queue=mgr, stop_event=stop_event)
    prev_handler = signal.getsignal(signal.SIGTERM)
    command = QueueWorkCommand()
    ctx, _ = console_ctx(app, ("--queue=default",), command=command, env_name="testing")
    task = asyncio.create_task(command.handle(ctx))
    await asyncio.sleep(0.03)
    stop_event.set()
    rc = await asyncio.wait_for(task, timeout=2.0)
    assert rc == 0
    assert signal.getsignal(signal.SIGTERM) == prev_handler


async def test_unique_locks_released_on_push_error_sync_fail_retry_and_chain() -> None:
    clock = FrozenClock(datetime(2026, 7, 1, tzinfo=UTC))
    cache = CacheManager({"default": MemoryStore(clock=clock)}, clock=clock)

    class _ExplodingDriver(MemoryDriver):
        def __init__(self) -> None:
            super().__init__(clock=clock)
            self.fail_push = True

        async def push(self, envelope: JobEnvelope) -> str:
            if self.fail_push:
                raise RuntimeError("push-boom")
            return await super().push(envelope)

    drv = _ExplodingDriver()
    mgr = QueueManager(drivers={"mem": drv}, default="mem", cache=cache, clock=clock)

    @mgr.register_job
    @dataclass
    class UJob:
        key: str
        should_fail: bool = False
        unique: bool = True
        unique_for: float = 60.0
        tries: int = 3

        def unique_id(self) -> str:
            return f"u:{self.key}"

        async def handle(self) -> None:
            if self.should_fail:
                raise RuntimeError("exec-boom")

    # Push failure releases lock immediately
    with pytest.raises(RuntimeError, match="push-boom"):
        await mgr.dispatch(UJob("k1"))
    drv.fail_push = False
    assert await mgr.dispatch(UJob("k1")) is not None

    # SyncDriver failure with tries=3 releases lock immediately
    sync_mgr = QueueManager(cache=cache, clock=clock)
    sync_mgr.register_job(UJob)
    with pytest.raises(RuntimeError, match="exec-boom"):
        await sync_mgr.dispatch(UJob("sync-k", should_fail=True))
    assert await sync_mgr.dispatch(UJob("sync-k", should_fail=False)) is not None

    # Chain acquires unique lock on follow-up job
    await drv.clear("default")
    await mgr.chain([UJob("c1"), UJob("c2")]).dispatch()
    assert await Worker(mgr, once=True).run() == 1
    assert await mgr.dispatch(UJob("c2")) is None  # held by queued chained job

    # Manual retry_failed acquires unique lock and blocks duplicate dispatch
    await drv.clear("default")
    await drv.push(
        JobEnvelope(id="f1", job_name=job_name_of(UJob), payload={"key": "rk"}, max_tries=1)
    )
    popped = await drv.pop(("default",))
    assert popped is not None
    env_u = JobEnvelope(
        id="f2",
        job_name=job_name_of(UJob),
        payload={"key": "rk"},
        unique_key="karu:q:unique:manual-rk",
        max_tries=1,
    )
    fid = await drv.fail(popped[0], env_u, RuntimeError("boom"), connection="mem")
    requeued = await mgr.retry_failed(fid)
    assert requeued.unique_owner is not None
    popped_rk = await drv.pop(("default",))
    assert popped_rk is not None
    await drv.ack(popped_rk[0])


async def test_task_go_does_not_inherit_db_tx_map() -> None:
    observed: list[tuple[tuple[str, Any], ...]] = []
    done = asyncio.Event()
    app = App(Options(env=read_testing_env()))
    async with app, enter_unit(app):
        tok = _db_tx_map.set((("db1", object()),))
        try:

            def _bg() -> None:
                observed.append(_db_tx_map.get())
                done.set()

            task_go(_bg)
            await asyncio.wait_for(done.wait(), timeout=2.0)
        finally:
            _db_tx_map.reset(tok)
    assert observed == [()]


async def test_on_one_server_prevents_duplicate_run_in_same_slot() -> None:
    hits: list[str] = []

    def configure(sched: Schedule) -> None:
        sched.call(lambda: hits.append("ran")).every_minute().on_one_server().name("once-job")

    app = App(Options(env=read_testing_env(), schedule=configure))
    t0 = datetime(2026, 3, 2, 10, 0, 0, tzinfo=UTC)
    app.set_clock(FrozenClock(t0))
    async with app:
        assert await app.schedule.run_due(app, now=t0) == ["once-job"]
        # Second run in the same minute slot MUST skip even though first run completed
        assert await app.schedule.run_due(app, now=t0) == []
        # Next minute slot runs again
        assert await app.schedule.run_due(app, now=t0 + timedelta(minutes=1)) == ["once-job"]
    assert len(hits) == 2


async def test_chain_catch_fires_on_final_job_and_db_batch_rejects_bad_cb() -> None:
    drv = MemoryDriver()
    mgr = QueueManager(drivers={"memory": drv}, default="memory")
    caught: list[str] = []

    @mgr.register_job
    @dataclass
    class ChainStep:
        name: str
        fail: bool = False
        tries: int = 1

        async def handle(self) -> None:
            if self.fail:
                raise RuntimeError(f"fail:{self.name}")

    on_catch = mgr.register_callback(
        lambda env, err: caught.append(f"{env.payload['name']}:{err}"), name="f15.catch"
    )
    await mgr.chain([ChainStep("first"), ChainStep("last", fail=True)]).catch(on_catch).dispatch()
    assert await Worker(mgr, once=True).run() == 1
    assert await Worker(mgr, once=True).run() == 1
    assert caught == ["last:fail:last"]

    # Unregistered / non-callable batch callbacks are rejected at dispatch time
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await create_queue_tables(schema_of(db))
        mgr.batches = DatabaseBatchStore(db)
        bad_cb: Any = "not-callable"
        with pytest.raises(QueueError, match="not registered"):
            await mgr.batch([]).then(bad_cb).dispatch()
    finally:
        await db.close()


def test_canonical_job_names_identity_check_and_dup_queued_listeners() -> None:
    def fn_alpha() -> None:
        return None

    def fn_beta() -> None:
        return None

    assert job_name_of(fn_alpha) != job_name_of(fn_beta)
    assert "builtins.function" not in job_name_of(fn_alpha)

    mgr = QueueManager()

    @mgr.register_job
    @dataclass
    class Legit:
        __karu_job_name__ = "shared.job"

        async def handle(self) -> None:
            return None

    @dataclass
    class Impostor:
        __karu_job_name__ = "shared.job"

        async def handle(self) -> None:
            return None

    assert mgr.registry.serialize(Legit())[0] == "shared.job"
    with pytest.raises(UnknownJobError):
        mgr.registry.serialize(Impostor())

    def listener_a(_ev: Any) -> None:
        return None

    def listener_b(_ev: Any) -> None:
        return None

    r1 = ListenerRegistration(_RegEvent, listener_a, queued=True, name="dup.q")
    r2 = ListenerRegistration(_RegEvent, listener_b, queued=True, name="dup.q")
    with pytest.raises(StartupError, match="Duplicate queued listener name"):
        App(Options(env=read_testing_env(), listeners=(r1, r2)))


def test_module_lookup_dicts_are_immutable() -> None:
    lazy_exports: Any = queue_mod._LAZY_DB_EXPORTS
    weekdays: Any = sched_helpers._WEEKDAYS
    assert isinstance(lazy_exports, MappingProxyType)
    assert isinstance(weekdays, MappingProxyType)
    with pytest.raises(TypeError):
        lazy_exports["X"] = ("a", "b")
    with pytest.raises(TypeError):
        weekdays["foo"] = 9


async def test_queue_migration_creates_queue_tables() -> None:
    from karu.queue import queue_migration
    from karu.testing import TestClient

    opts = Options(env=read_testing_env(), migrations=(queue_migration(),))
    async with TestClient(opts) as client, client.refresh_database():
        s = schema_of(client.app.db)
        assert await s.has_table("jobs")
        assert await s.has_table("failed_jobs")
        assert await s.has_table("job_batches")
