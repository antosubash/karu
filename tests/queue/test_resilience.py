"""Regression tests: worker survives bookkeeping errors (renderfarm F6), queued listener
routing via Registrar.listen (renderfarm F3, auction #7, pulse #7), QUEUE_PREFIX (pulse #11).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from karu import App, Options, StartupError
from karu.config.env import Env
from karu.event import ListenerRegistration
from karu.queue import (
    Batch,
    BatchOutcome,
    JobProcessing,
    MemoryBatchStore,
    MemoryDriver,
    QueueManager,
    RedisDriver,
    Worker,
    job,
)

SEEN: dict[str, list[str]] = {}


@dataclass
class _Reporter:
    errors: list[tuple[str, str]]

    async def report(self, exc: BaseException, **context: Any) -> None:
        self.errors.append((str(context.get("phase")), str(exc)))


@dataclass
class _FakeApp:
    error_reporter: _Reporter
    logger: Any = None


class _LockedStore(MemoryBatchStore):
    """Batch store whose record_success fails like SQLite's 'database is locked'."""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    async def record_success(self, batch_id: str) -> BatchOutcome | None:
        if self.failures != 0:
            self.failures -= 1
            raise RuntimeError("(sqlite3.OperationalError) database is locked")
        return await super().record_success(batch_id)


@job(name="rs.finally")
def rs_finally(batch: Batch) -> None:
    SEEN.setdefault(batch.name, []).append("finally")


@job(name="rs.step", tries=2, backoff=(0.0,))
@dataclass
class Step:
    token: str
    n: int

    async def handle(self) -> None:
        SEEN.setdefault(self.token, []).append(f"ran-{self.n}")


def _mgr(store: Any, reporter: _Reporter) -> QueueManager:
    mgr = QueueManager(drivers={"memory": MemoryDriver()}, default="memory", batches=store)
    mgr.app = _FakeApp(reporter)
    mgr.register_job(Step)
    mgr.register_callback(rs_finally)
    return mgr


async def test_worker_survives_persistent_batch_bookkeeping_errors() -> None:
    token = f"lock-{uuid.uuid4().hex}"
    reporter = _Reporter([])
    mgr = _mgr(_LockedStore(failures=-1), reporter)
    await mgr.batch([Step(token, i) for i in range(5)]).name(token).finally_(rs_finally).dispatch()
    worker = Worker(mgr, concurrency=2, stop_when_empty=True)
    assert await worker.run() == 5  # previously the first error escaped Worker.run
    assert sorted(SEEN[token]) == [f"ran-{i}" for i in range(5)]  # each ran exactly once
    assert worker.succeeded_count == 5
    assert {event for event, _ in reporter.errors} == {"queue.job.bookkeeping_failed"}
    assert all("database is locked" in msg for _, msg in reporter.errors)


async def test_transient_batch_bookkeeping_error_is_retried_and_batch_finishes() -> None:
    token = f"flaky-{uuid.uuid4().hex}"
    reporter = _Reporter([])
    store = _LockedStore(failures=2)
    mgr = _mgr(store, reporter)
    batch = (
        await mgr.batch([Step(token, 0), Step(token, 1)])
        .name(token)
        .finally_(rs_finally)
        .dispatch()
    )
    assert await Worker(mgr, stop_when_empty=True).run() == 2
    done = await store.find(batch.id)
    assert done is not None and done.finished()
    assert SEEN[token].count("finally") == 1
    assert reporter.errors == []


async def test_crash_outside_job_body_releases_then_fails_job_and_worker_lives() -> None:
    token = f"crash-{uuid.uuid4().hex}"
    reporter = _Reporter([])
    drv = MemoryDriver()
    events: Any = type("Ev", (), {})()

    def _dispatch(event: Any) -> None:
        if isinstance(event, JobProcessing) and event.envelope.payload.get("n") == 0:
            raise RuntimeError("listener exploded")

    events.dispatch = _dispatch
    mgr = QueueManager(drivers={"memory": drv}, default="memory", events=events)
    mgr.app = _FakeApp(reporter)
    mgr.register_job(Step)
    await mgr.bulk([Step(token, 0), Step(token, 1)])
    worker = Worker(mgr, stop_when_empty=True)
    assert await worker.run() == 3  # job 0 released once, then failed; job 1 succeeds
    assert SEEN[token] == ["ran-1"]
    assert worker.released_count == 1 and worker.failed_count == 1
    assert len(await drv.failed_jobs()) == 1
    assert [e for e, _ in reporter.errors].count("queue.worker.job_crashed") == 2


# --- Queued listeners: queued / connection / queue end to end --------------------------


@dataclass
class OrderShipped:
    token: str


def ship_listener(event: OrderShipped) -> None:
    SEEN.setdefault(event.token, []).append("listener")


def mail_listener(event: OrderShipped) -> None:
    SEEN.setdefault(event.token, []).append("mail")


async def test_registrar_listen_queued_honours_connection_and_queue() -> None:
    token = f"ql-{uuid.uuid4().hex}"

    def register(r: Any) -> None:
        r.listen(OrderShipped, ship_listener, queued=True, connection="memory", queue="events")

    app = App(
        Options(
            env=Env({"QUEUE_DRIVER": "sync"}),
            register=register,
            listeners=(
                ListenerRegistration(
                    OrderShipped, mail_listener, queued=True, connection="memory", queue="mail"
                ),
            ),
        )
    )
    regs = [r for r in app.events.registrations() if r.event_type is OrderShipped]
    assert [(r.queued, r.connection, r.queue, r.after_commit) for r in regs] == [
        (True, "memory", "events", True),
        (True, "memory", "mail", False),  # raw ListenerRegistration keeps its own default
    ]
    async with app.scope():
        await app.events.dispatch(OrderShipped(token))
    assert SEEN.get(token) is None  # not run inline on the default (sync) connection
    mem = app.queue.use("memory")
    assert await mem.size("events") == 1 and await mem.size("mail") == 1
    worker = Worker(app.queue, connection="memory", queues=("events", "mail"), stop_when_empty=True)
    assert await worker.run() == 2
    assert sorted(SEEN[token]) == ["listener", "mail"]
    await app.close()


def test_queued_listener_unknown_connection_and_misuse_fail_at_boot() -> None:
    def bad_conn(r: Any) -> None:
        r.listen(OrderShipped, ship_listener, queued=True, connection="nope")

    with pytest.raises(StartupError, match="unknown queue connection 'nope'"):
        App(Options(env=Env({"QUEUE_DRIVER": "sync"}), register=bad_conn))

    def not_queued(r: Any) -> None:
        r.listen(OrderShipped, ship_listener, queue="events")

    with pytest.raises(StartupError, match="not queued=True"):
        App(Options(env=Env({"QUEUE_DRIVER": "sync"}), register=not_queued))


# --- QUEUE_PREFIX ------------------------------------------------------------------------


def test_queue_prefix_env_reaches_redis_driver_and_is_validated() -> None:
    import dataclasses

    env = {"QUEUE_DRIVER": "redis", "REDIS_URL": "redis://127.0.0.1:6379/11"}
    app = App(
        Options(
            env=Env(env),
            configure=lambda cfg, _: dataclasses.replace(
                cfg, queue=dataclasses.replace(cfg.queue, prefix="shop_q:")
            ),
        )
    )
    assert app.config.queue.prefix == "shop_q:"
    drv = app.queue.use("redis")
    assert isinstance(drv, RedisDriver) and drv.prefix == "shop_q:"
    assert App(Options(env=Env(env))).config.queue.prefix == "karu_q:"
    with pytest.raises(StartupError, match="QUEUE_PREFIX"):
        App(
            Options(
                env=Env(env),
                configure=lambda cfg, _: dataclasses.replace(
                    cfg, queue=dataclasses.replace(cfg.queue, prefix="bad prefix*")
                ),
            )
        )
