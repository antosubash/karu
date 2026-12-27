"""Regression tests: batch/chain callbacks are durable across processes (renderfarm F1/F2/F4).

Callbacks are stored as JSON with the batch record (or chain envelope), resolved through
the startup allowlist on whichever worker settles the batch, and fire exactly once.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options
from karu._internal.json import SecretStr
from karu.config.env import Env
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.queue import (
    Batch,
    DatabaseBatchStore,
    JobEnvelope,
    MemoryBatchStore,
    MemoryDriver,
    QueueError,
    QueueManager,
    RedisBatchStore,
    Worker,
    create_queue_tables,
    job,
    require_app,
)
from karu.redis import Connections
from karu.schema import Schema
from karu.testing.contracts import contract_batch_repository
from karu.testing.services import require_postgres, require_redis

# Each callback records (stage, batch id, id(App that ran it)) so tests can prove which
# App instance ran it. Keyed per test token to stay isolated under xdist/randomly.
CALLS: dict[str, list[tuple[str, str, int]]] = {}


def _record(stage: str, batch: Batch) -> None:
    token = str(batch.name)
    CALLS.setdefault(token, []).append((stage, batch.id, id(require_app("test.cb"))))


@job(name="xp.then")
def on_then(batch: Batch) -> None:
    _record("then", batch)


@job(name="xp.catch")
async def on_catch(batch: Batch, err: BaseException) -> None:
    _record(f"catch:{type(err).__name__}:{err}", batch)


@job(name="xp.finally")
def on_finally(batch: Batch) -> None:
    _record("finally", batch)


@job(name="xp.chain_catch")
def on_chain_catch(env: JobEnvelope, err: BaseException) -> None:
    CALLS.setdefault(str(env.payload["token"]), []).append(
        (f"chain-catch:{env.payload['n']}:{err}", env.chain_id or "", id(require_app("cb")))
    )


@job(name="xp.work", tries=1)
@dataclass
class Work:
    token: str
    n: int
    fail: bool = False

    async def handle(self) -> None:
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError(f"boom-{self.n}")


@job(name="xp.notify", tries=1)
@dataclass
class Notify:
    token: str

    async def handle(self) -> None:
        CALLS.setdefault(self.token, []).append(("notify-job", "", id(require_app("cb"))))


JOBS = (Work, Notify, on_then, on_catch, on_finally, on_chain_catch)


def _app(env: dict[str, str], db: Any = None, *, configure: Any = None) -> App:
    return App(Options(env=Env(env), jobs=JOBS, db=db, configure=configure))


async def _run_until_empty(app: App, *, concurrency: int = 4) -> int:
    return await Worker(app.queue, concurrency=concurrency, stop_when_empty=True).run()


def _stages(token: str) -> list[str]:
    return sorted(stage for stage, _, _ in CALLS.get(token, []))


# --- Fail-fast validation -------------------------------------------------------------


async def test_unregistered_lambdas_and_closures_fail_fast_at_dispatch() -> None:
    drv = MemoryDriver()
    mgr = QueueManager(drivers={"memory": drv}, default="memory")
    mgr.register_job(Work)

    def closure(_b: Batch) -> None:
        return None

    for builder in (
        lambda: mgr.batch([Work("t", 1)]).then(lambda b: None),
        lambda: mgr.batch([Work("t", 1)]).catch(closure),
        lambda: mgr.batch([Work("t", 1)]).finally_(print),
        lambda: mgr.batch([Work("t", 1)]).then(Notify("x")),  # unregistered job class
    ):
        with pytest.raises(QueueError, match="not registered"):
            await builder().dispatch()
    with pytest.raises(QueueError, match=r"Chain catch callback .* not registered"):
        await mgr.chain([Work("t", 1)]).catch(lambda e, x: None).dispatch()
    assert await drv.size("default") == 0  # nothing pushed before validation


async def test_memory_store_runs_registered_callbacks_once_with_error_and_jobs() -> None:
    token = f"mem-{uuid.uuid4().hex}"
    mgr = QueueManager(drivers={"memory": MemoryDriver()}, default="memory")
    for item in JOBS:
        mgr.register_job(item)
    batch = (
        await mgr.batch([Work(token, 1, fail=True), Work(token, 2), Work(token, 3, fail=True)])
        .name(token)
        .allow_failures()
        .then(on_then)
        .catch(on_catch, Notify(token))
        .finally_(on_finally)
        .dispatch()
    )
    assert "callbacks" in batch.options
    assert await Worker(mgr, stop_when_empty=True).run() == 4  # 3 jobs + Notify callback job
    stages = [s for s, _, _ in CALLS[token]]
    assert sorted(stages) == ["catch:RuntimeError:boom-1", "finally", "notify-job"]


async def test_empty_batch_runs_then_and_finally_immediately() -> None:
    token = f"empty-{uuid.uuid4().hex}"
    mgr = QueueManager(drivers={"memory": MemoryDriver()}, default="memory")
    for item in JOBS:
        mgr.register_job(item)
    app = _app({"QUEUE_DRIVER": "memory"})
    mgr.app = app
    async with app.scope():
        await mgr.batch([]).name(token).then(on_then).finally_(on_finally).dispatch()
    assert _stages(token) == ["finally", "then"]


# --- Store contracts against real backends (two handles, no shared process state) ----


async def test_batch_repository_contract_memory_and_sqlite_file(tmp_path: Path) -> None:
    await contract_batch_repository(MemoryBatchStore())
    url = f"sqlite+aiosqlite:///{tmp_path / 'contract.sqlite'}"
    db_a = open_db(DatabaseConfig(url=SecretStr(url)))
    db_b = open_db(DatabaseConfig(url=SecretStr(url)))
    try:
        await create_queue_tables(Schema(db_a))
        await contract_batch_repository(DatabaseBatchStore(db_a), DatabaseBatchStore(db_b))
    finally:
        await db_a.close()
        await db_b.close()


async def _pg_schema_db(schema: str, pg_url: str) -> Any:
    from sqlalchemy import event

    db = open_db(DatabaseConfig(url=SecretStr(pg_url)))

    @event.listens_for(db.primary_engine.sync_engine, "connect")
    def _set_search_path(dbapi_conn: Any, _rec: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute(f'SET search_path TO "{schema}"')
        cur.close()
        dbapi_conn.commit()

    return db


@pytest.fixture
async def pg_schema() -> AsyncIterator[tuple[str, str]]:
    pg_url = require_postgres()
    schema = f"karu_qd_{uuid.uuid4().hex[:12]}"
    admin = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    await admin.exec(f'CREATE SCHEMA "{schema}"')
    try:
        yield schema, pg_url
    finally:
        await admin.exec(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()


async def test_batch_repository_contract_postgres(pg_schema: tuple[str, str]) -> None:
    schema, pg_url = pg_schema
    db_a, db_b = await _pg_schema_db(schema, pg_url), await _pg_schema_db(schema, pg_url)
    try:
        await create_queue_tables(Schema(db_a))
        await contract_batch_repository(DatabaseBatchStore(db_a), DatabaseBatchStore(db_b))
    finally:
        await db_a.close()
        await db_b.close()


@pytest.fixture
async def redis_prefix() -> AsyncIterator[tuple[str, str]]:
    redis_url = require_redis()
    prefix = f"kqd_{uuid.uuid4().hex[:10]}:"
    yield prefix, redis_url
    conns = Connections({"default": redis_url})
    client = conns.from_()
    try:
        keys = [k async for k in client.scan_iter(match=f"{prefix}*")]
        if keys:
            await client.delete(*keys)
    finally:
        await conns.close()


async def test_batch_repository_contract_redis(redis_prefix: tuple[str, str]) -> None:
    prefix, redis_url = redis_prefix
    conns_a, conns_b = Connections({"default": redis_url}), Connections({"default": redis_url})
    try:
        await contract_batch_repository(
            RedisBatchStore(conns_a.from_(), prefix=prefix),
            RedisBatchStore(conns_b.from_(), prefix=prefix),
        )
    finally:
        await conns_a.close()
        await conns_b.close()


# --- Two Apps sharing one backend: dispatch on A, work on B (and C concurrently) -------


async def _dispatch_and_work(app_a: App, workers: list[App], token: str, n_jobs: int) -> None:
    batch = (
        await app_a.queue.batch([Work(token, i) for i in range(n_jobs)])
        .name(token)
        .then(on_then)
        .catch(on_catch)
        .finally_(on_finally)
        .dispatch(after_commit=False)
    )
    await asyncio.gather(*(_run_until_empty(w) for w in workers))
    assert _stages(token) == ["finally", "then"]
    runner_ids = {app_id for _, _, app_id in CALLS[token]}
    assert id(app_a) not in runner_ids
    assert runner_ids <= {id(w) for w in workers}
    done = await workers[0].queue.batches.find(batch.id)
    assert done is not None and done.finished() and done.pending_jobs == 0

    fail_token = f"{token}-f"
    await (
        app_a.queue.batch([Work(fail_token, 0, fail=True), Work(fail_token, 1, fail=True)])
        .name(fail_token)
        .allow_failures()
        .then(on_then)
        .catch(on_catch)
        .finally_(on_finally)
        .dispatch(after_commit=False)
    )
    await asyncio.gather(*(_run_until_empty(w) for w in workers))
    stages = _stages(fail_token)
    assert stages[-1] == "finally" and len(stages) == 2, stages
    assert stages[0].startswith("catch:RuntimeError:boom-")


async def test_two_apps_sqlite_file_callbacks_fire_once_on_worker_app(tmp_path: Path) -> None:
    token = f"sq-{uuid.uuid4().hex}"
    env = {"QUEUE_DRIVER": "database", "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'q.sqlite'}"}
    app_a, app_b, app_c = _app(env), _app(env), _app(env)
    try:
        await create_queue_tables(Schema(app_a.db))
        await _dispatch_and_work(app_a, [app_b, app_c], token, n_jobs=24)
    finally:
        for app in (app_a, app_b, app_c):
            await app.close()


async def test_two_apps_postgres_concurrent_workers_fire_callbacks_once(
    pg_schema: tuple[str, str],
) -> None:
    schema, pg_url = pg_schema
    token = f"pg-{uuid.uuid4().hex}"
    dbs = [await _pg_schema_db(schema, pg_url) for _ in range(3)]
    env = {"QUEUE_DRIVER": "database"}
    apps = [_app(env, db=db) for db in dbs]
    try:
        await create_queue_tables(Schema(dbs[0]))
        await _dispatch_and_work(apps[0], apps[1:], token, n_jobs=40)
    finally:
        for app in apps:
            await app.close()
        for db in dbs:
            await db.close()


async def test_two_apps_redis_driver_supports_batches_and_prefix(
    redis_prefix: tuple[str, str],
) -> None:
    prefix, redis_url = redis_prefix
    token = f"rd-{uuid.uuid4().hex}"
    env = {"QUEUE_DRIVER": "redis", "REDIS_URL": redis_url}
    apps = [
        _app(env, configure=lambda c, _: replace(c, queue=replace(c.queue, prefix=prefix)))
        for _ in range(3)
    ]
    try:
        assert isinstance(apps[0].queue.batches, RedisBatchStore)
        assert apps[0].queue.use("redis").prefix == prefix
        await _dispatch_and_work(apps[0], apps[1:], token, n_jobs=40)
        client = apps[0].redis.from_()
        keys = [k async for k in client.scan_iter(match=f"{prefix}batch:*")]
        assert keys, "batch state must live under queue.prefix"
    finally:
        for app in apps:
            await app.close()


async def test_chain_catch_runs_on_other_app_with_real_exception(tmp_path: Path) -> None:
    token = f"ch-{uuid.uuid4().hex}"
    env = {"QUEUE_DRIVER": "database", "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'c.sqlite'}"}
    app_a, app_b = _app(env), _app(env)
    try:
        await create_queue_tables(Schema(app_a.db))
        await (
            app_a.queue.chain([Work(token, 0), Work(token, 1, fail=True), Work(token, 2)])
            .catch(on_chain_catch, Notify(token))
            .dispatch(after_commit=False)
        )
        await _run_until_empty(app_b, concurrency=1)
        calls = CALLS[token]
        assert sorted(c[0] for c in calls) == ["chain-catch:1:boom-1", "notify-job"]
        assert {c[2] for c in calls} == {id(app_b)}
    finally:
        await app_a.close()
        await app_b.close()


# --- A real second OS process ----------------------------------------------------------

_CHILD = textwrap.dedent(
    """
    import asyncio, sys
    sys.path.insert(0, sys.argv[2])
    import test_durability as m
    from karu.queue import Worker

    async def main() -> None:
        app = m._app({"QUEUE_DRIVER": "database", "DB_URL": sys.argv[1]})
        try:
            await Worker(app.queue, concurrency=4, stop_when_empty=True).run()
            for token, calls in sorted(m.CALLS.items()):
                for stage, _bid, _app in calls:
                    print(f"CALL {token} {stage}")
        finally:
            await app.close()

    asyncio.run(main())
    """
)


@pytest.mark.timeout(600)  # longer than the limit of the program it starts
async def test_subprocess_worker_runs_callbacks_dispatched_by_parent(tmp_path: Path) -> None:
    token = f"os-{uuid.uuid4().hex}"
    url = f"sqlite+aiosqlite:///{tmp_path / 'os.sqlite'}"
    app_a = _app({"QUEUE_DRIVER": "database", "DB_URL": url})
    try:
        await create_queue_tables(Schema(app_a.db))
        batch = (
            await app_a.queue.batch([Work(token, i) for i in range(10)])
            .name(token)
            .then(on_then)
            .finally_(on_finally)
            .dispatch(after_commit=False)
        )
        await (
            app_a.queue.chain([Work(token, 99, fail=True)])
            .catch(on_chain_catch)
            .dispatch(after_commit=False)
        )
        tests_dir = str(Path(__file__).resolve().parent)
        proc = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", _CHILD, url, tests_dir],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        stdout = str(proc.stdout)
        lines = sorted(line for line in stdout.splitlines() if line.startswith("CALL"))
        assert lines == [
            f"CALL {token} chain-catch:99:boom-99",
            f"CALL {token} finally",
            f"CALL {token} then",
        ]
        assert CALLS.get(token) is None  # nothing ran in the dispatching process
        done = await app_a.queue.batches.find(batch.id)
        assert done is not None and done.finished()
    finally:
        await app_a.close()
