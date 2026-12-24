"""Tests for karu.workflow recovery: dead workers, run leases, unique step names, default store."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest

import karu
from karu import App, Options
from karu.config.env import Env, read_testing_env
from karu.crypt import Encrypter, generate_key
from karu.queue import MemoryDriver, Worker
from karu.testing import RefreshDatabase, TestClient
from karu.workflow import (
    DatabaseWorkflowStore,
    MemoryWorkflowStore,
    StepFailedError,
    Workflow,
    WorkflowContext,
    WorkflowError,
    WorkflowManager,
    WorkflowRun,
    workflows_migration,
)

STORES = pytest.mark.parametrize("store_kind", ["memory", "database"])
calls: list[str] = []


@pytest.fixture(autouse=True)
def _reset_calls() -> None:
    calls.clear()


def _record(name: str) -> Callable[[], str]:
    def _fn() -> str:
        calls.append(name)
        return name

    return _fn


class ChargeAndShip(Workflow):
    name = "recovery.order"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return [
            await ctx.step("charge", _record("charge")),
            await ctx.step("ship", _record("ship")),
        ]


@asynccontextmanager
async def _running_app(
    tmp_path: Path, store_kind: str, *workflows: type[Any]
) -> AsyncGenerator[tuple[TestClient, MemoryDriver]]:
    queue = MemoryDriver()
    app = App(
        Options(
            env=read_testing_env(
                {
                    "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'wf.db'}",
                    "QUEUE_DRIVER": "memory",
                    "WORKFLOW_STORE": store_kind,
                }
            ),
            migrations=(workflows_migration(),),
            workflows=workflows,
            queue_connections={"memory": queue},
        )
    )
    try:
        await app.migrator().run()
        async with TestClient(app) as client:
            queue._clock = app.clock
            async with client.scope():
                yield client, queue
    finally:
        await app.close()


async def _drain(client: TestClient) -> None:
    await Worker(client.app.queue, stop_when_empty=True, log_jobs=False).run()


async def _start_on_worker_that_dies(client: TestClient, queue: MemoryDriver) -> WorkflowRun:
    """Leave exactly what a killed worker leaves: a reserved job and a claimed, unfinished run."""
    run_id = await karu.workflow.start(ChargeAndShip)
    assert await queue.pop(["default"]) is not None
    store = client.app.workflows.store
    claimed = await store.claim_run(run_id, now=client.app.clock.now())
    assert claimed is not None
    await store.record_event(run_id, "step", "charge", "charge", now=client.app.clock.now())
    return claimed


# --- Dead workers ---


@STORES
async def test_run_continues_when_the_queue_redelivers_a_dead_workers_job(
    tmp_path: Path, store_kind: str
) -> None:
    async with _running_app(tmp_path, store_kind, ChargeAndShip) as (client, queue):
        run = await _start_on_worker_that_dies(client, queue)

        client.travel(timedelta(seconds=91))
        await _drain(client)

        done = await karu.workflow.status(run.id)
        assert done.status == "completed"
        assert done.result == ["charge", "ship"]
        assert calls == ["ship"]


@STORES
async def test_retry_restarts_a_run_whose_worker_and_job_are_gone(
    tmp_path: Path, store_kind: str
) -> None:
    async with _running_app(tmp_path, store_kind, ChargeAndShip) as (client, queue):
        run = await _start_on_worker_that_dies(client, queue)
        await queue.clear()
        with pytest.raises(WorkflowError, match="a worker is running it"):
            await karu.workflow.retry(run.id)

        client.travel(timedelta(seconds=61))
        result = await client.command().run("workflow:retry", run.id)
        assert result.exit_code == 0, result.output
        await _drain(client)

        assert (await karu.workflow.status(run.id)).status == "completed"
        assert calls == ["ship"]


async def test_retry_wakes_a_sleeping_run_whose_job_is_gone(tmp_path: Path) -> None:
    class Sleeper(Workflow):
        name = "recovery.sleeper"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            await ctx.sleep(3600)
            return "awake"

    async with _running_app(tmp_path, "memory", Sleeper) as (client, queue):
        run_id = await karu.workflow.start(Sleeper)
        await _drain(client)
        await queue.clear()

        await karu.workflow.retry(run_id)
        await _drain(client)
        assert (await karu.workflow.status(run_id)).status == "waiting"
        client.travel(timedelta(hours=1))
        await _drain(client)
        assert (await karu.workflow.status(run_id)).result == "awake"


async def test_child_started_by_a_worker_that_died_is_not_started_twice() -> None:
    class Parent(Workflow):
        name = "recovery.child_once"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            try:
                return await ctx.child(ChargeAndShip)
            except WorkflowError:
                return "handled as a failed child"

    class WorkerDied(BaseException):
        pass

    class DiesAfterStartingChild(MemoryWorkflowStore):
        dying = True

        async def record_event(self, run_id: str, kind: str, *args: Any, **kwargs: Any) -> Any:
            if kind == "child" and self.dying:
                self.dying = False
                raise WorkerDied
            return await super().record_event(run_id, kind, *args, **kwargs)

    manager = WorkflowManager(workflows=(Parent, ChargeAndShip), store=DiesAfterStartingChild())
    parent_id = await manager.start(Parent)
    with pytest.raises(WorkerDied):
        await manager.run_once(parent_id)
    await manager.run_once(parent_id)
    children = [r for r in await manager.list_runs() if r.parent_run_id == parent_id]
    assert len(children) == 1
    await manager.run_once(children[0].id)
    done = await manager.run_once(parent_id)
    assert done is not None and done.result == ["charge", "ship"]


async def test_retry_requeues_a_pending_run_whose_job_is_gone(tmp_path: Path) -> None:
    async with _running_app(tmp_path, "memory", ChargeAndShip) as (client, queue):
        run_id = await karu.workflow.start(ChargeAndShip)
        await queue.clear()
        await karu.workflow.retry(run_id)
        await _drain(client)
        assert (await karu.workflow.status(run_id)).status == "completed"


@STORES
async def test_job_redelivered_while_the_run_is_held_is_kept_for_later(
    tmp_path: Path, store_kind: str
) -> None:
    async with _running_app(tmp_path, store_kind, ChargeAndShip) as (client, queue):
        run = await _start_on_worker_that_dies(client, queue)
        client.travel(timedelta(seconds=50))
        assert run.lease_token is not None
        assert await client.app.workflows.store.renew_lease(
            run.id, run.lease_token, now=client.app.clock.now()
        )

        client.travel(timedelta(seconds=41))  # the queue gives up on the job before the lease ends
        await _drain(client)
        assert (await karu.workflow.status(run.id)).status == "running"
        assert calls == []

        client.travel(timedelta(seconds=20))
        await _drain(client)
        assert (await karu.workflow.status(run.id)).status == "completed"


@STORES
async def test_cancelled_turn_gives_the_run_back_immediately(
    tmp_path: Path, store_kind: str
) -> None:
    started = asyncio.Event()

    class Slow(Workflow):
        name = "recovery.slow"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            async def _hang_once() -> str:
                calls.append("slow")
                if len(calls) == 1:
                    started.set()
                    await asyncio.Event().wait()
                return "ok"

            return await ctx.step("slow", _hang_once)

    async with _running_app(tmp_path, store_kind, Slow) as (client, _queue):
        run_id = await karu.workflow.start(Slow)
        turn = asyncio.create_task(client.app.workflows.run_once(run_id))
        await started.wait()
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        assert (await karu.workflow.status(run_id)).status == "pending"

        await _drain(client)
        assert (await karu.workflow.status(run_id)).status == "completed"


async def test_parent_wakes_when_the_worker_died_right_after_its_child_finished(
    tmp_path: Path,
) -> None:
    class Parent(Workflow):
        name = "recovery.parent"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return await ctx.child(ChargeAndShip)

    async with _running_app(tmp_path, "memory", Parent, ChargeAndShip) as (client, queue):
        parent_id = await karu.workflow.start(Parent)
        workflows = client.app.workflows
        await workflows.run_once(parent_id)
        handled = await queue.pop(["default"])  # the parent's own wake-up
        assert handled is not None
        await queue.ack(handled[0])
        assert await queue.pop(["default"]) is not None  # the child's
        child = (await karu.workflow.list_runs(status="pending"))[0]
        await workflows.store.transition_status(
            child.id, "completed", expected_statuses=(child.status,), result="shipped"
        )

        client.travel(timedelta(seconds=91))
        await _drain(client)
        parent = await karu.workflow.status(parent_id)
        assert parent.status == "completed"
        assert parent.result == "shipped"


# --- Leases ---


async def test_long_turn_keeps_its_lease_until_it_finishes() -> None:
    class Long(Workflow):
        name = "recovery.long"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            await ctx.step("long", lambda: asyncio.sleep(0.9))
            return "ok"

    manager = WorkflowManager(workflows=(Long,), lease_seconds=0.3)
    run_id = await manager.start(Long)
    turn = asyncio.create_task(manager.run_once(run_id))
    await asyncio.sleep(0.6)
    other = await manager.run_once(run_id)
    assert other is not None and other.status == "running"
    done = await turn
    assert done is not None and done.status == "completed"


@STORES
async def test_turn_that_lost_its_run_neither_starts_steps_nor_overwrites_it(
    tmp_path: Path, store_kind: str
) -> None:
    class TakenOver(Workflow):
        name = "recovery.taken_over"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            async def _lose_run() -> str:
                client.travel(timedelta(seconds=61))
                taken = await client.app.workflows.store.claim_run(
                    ctx.run_id, now=client.app.clock.now()
                )
                assert taken is not None
                return "stale"

            with contextlib.suppress(Exception):
                await ctx.step("first", _lose_run)
            await ctx.step("second", _record("second"))
            return "stale"

    async with _running_app(tmp_path, store_kind, TakenOver) as (client, _queue):
        run_id = await karu.workflow.start(TakenOver)
        await client.app.workflows.run_once(run_id)
        run = await karu.workflow.status(run_id)
        assert run.status == "running"
        assert run.result is None
        assert calls == []
        assert await karu.workflow.history(run_id) == []


# --- Names used once ---


async def _run_inline(workflow: type[Any]) -> WorkflowRun:
    manager = WorkflowManager(workflows=(workflow,))
    run = await manager.run_once(await manager.start(workflow))
    assert run is not None
    return run


async def test_two_steps_with_the_same_name_fail_the_run() -> None:
    class SameName(Workflow):
        name = "names.same"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            await ctx.step("email", _record("first"))
            await ctx.step("email", _record("second"))

    run = await _run_inline(SameName)
    assert run.status == "failed"
    assert "'email' is used twice" in (run.error or "")
    assert calls == ["first"]


async def test_concurrent_steps_with_the_same_name_fail_the_run() -> None:
    class Concurrent(Workflow):
        name = "names.concurrent"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            await asyncio.gather(
                ctx.step("email", lambda: asyncio.sleep(0)),
                ctx.step("email", lambda: asyncio.sleep(0)),
            )

    run = await _run_inline(Concurrent)
    assert run.status == "failed"
    assert "'email' is used twice" in (run.error or "")


async def test_step_that_raised_can_be_tried_again_under_its_name() -> None:
    class HandRetried(Workflow):
        name = "names.hand_retried"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            def _flaky() -> str:
                calls.append("try")
                if len(calls) < 3:
                    raise OSError("busy")
                return "sent"

            while True:
                try:
                    return await ctx.step("send", _flaky)
                except StepFailedError:
                    continue

    run = await _run_inline(HandRetried)
    assert run.status == "completed"
    assert run.result == "sent"


@pytest.mark.parametrize("kind", ["sleep", "signal", "child", "now", "uuid", "drain", "token"])
async def test_explicit_keys_can_only_be_used_once(kind: str) -> None:
    class Child(Workflow):
        name = "names.child"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return "ok"

    class SameKey(Workflow):
        name = "names.same_key"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            operations: dict[str, Callable[[], Any]] = {
                "sleep": lambda: ctx.sleep(0, key="k"),
                "signal": lambda: ctx.wait_for_signal("go", key="k"),
                "child": lambda: ctx.child(Child, key="k"),
                "now": lambda: ctx.now(key="k"),
                "uuid": lambda: ctx.uuid(key="k"),
                "drain": lambda: ctx.inbox("go").drain(key="k"),
                "token": lambda: ctx.claim_token("go", key="k"),
            }
            await operations[kind]()
            await operations[kind]()

    encrypter = Encrypter(generate_key())
    manager = WorkflowManager(workflows=(SameKey, Child), encrypter=encrypter)
    run_id = await manager.start(SameKey)
    await manager.signal(run_id, "go", 1)
    await manager.signal(run_id, "go", 2)
    await manager.run_once(run_id)
    for child in await manager.list_runs(status="pending"):
        await manager.run_once(child.id)
        await manager.run_once(run_id)
    run = await manager.status(run_id)
    assert run.status == "failed"
    assert "'k' is used twice" in (run.error or "")


# --- Retried steps and parallel branches ---


async def test_retried_attempts_replay_the_steps_they_already_finished() -> None:
    calls: list[str] = []

    class Nested(Workflow):
        name = "retry.nested"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            async def save(name: str) -> Any:
                return await ctx.step(name, lambda: calls.append(name) or name)

            async def flaky() -> Any:
                token = await save("token")
                calls.append("outer")
                if calls.count("outer") < 3:
                    raise ConnectionError("try again")
                return token

            def sometimes() -> str:
                calls.append("sometimes")
                if calls.count("sometimes") < 2:
                    raise ConnectionError("branch")
                return "ok"

            async def group() -> list[Any]:
                return await ctx.parallel(partial(save, "branch"), sometimes)

            try:
                results = await group()
            except StepFailedError:
                results = await group()  # another group, so it runs all of its branches
            return [*results, await ctx.step("outer", flaky, tries=3)]

    manager = WorkflowManager(workflows=(Nested,))
    run_id = await manager.start(Nested)
    await manager.run_once(run_id)
    run = await manager.status(run_id)
    assert (run.status, run.result) == ("completed", ["branch", "ok", "token"]), run.error
    assert [calls.count(name) for name in ("branch", "token", "outer")] == [2, 1, 3]


@pytest.mark.parametrize("kind", ["drain", "receive"])
async def test_retried_attempt_replays_the_signals_it_already_read(kind: str) -> None:
    attempts: list[Any] = []

    class Read(Workflow):
        name = "retry.read"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            async def read() -> Any:
                inbox = ctx.inbox("go")
                got = await (inbox.drain(key="k") if kind == "drain" else inbox.receive(key="k"))
                attempts.append(got)
                if len(attempts) == 1:
                    raise ConnectionError("try again")
                return got

            return await ctx.step("read", read, tries=2)

    manager = WorkflowManager(workflows=(Read,))
    run_id = await manager.start(Read)
    await manager.signal(run_id, "go", 1)
    await manager.signal(run_id, "go", 2)
    await manager.run_once(run_id)
    run = await manager.status(run_id)
    assert run.status == "completed", run.error
    assert attempts == ([[1, 2], [1, 2]] if kind == "drain" else [1, 1])


@pytest.mark.parametrize("nesting", ["step", "parallel"])
async def test_failed_work_does_not_share_inner_results(nesting: str) -> None:
    class Fallback(Workflow):
        name = "retry.fallback"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            async def primary() -> Any:
                await ctx.step("fetch", lambda: "primary")
                raise ConnectionError("down")

            async def fallback() -> Any:
                return await ctx.step("fetch", lambda: "fallback")

            async def run(name: str, fn: Callable[[], Any]) -> Any:
                return await (ctx.step(name, fn) if nesting == "step" else ctx.parallel(fn))

            with contextlib.suppress(StepFailedError):
                await run("primary", primary)
            return await run("fallback", fallback)

    manager = WorkflowManager(workflows=(Fallback,))
    run_id = await manager.start(Fallback)
    await manager.run_once(run_id)
    run = await manager.status(run_id)
    assert run.status == "completed", run.error
    assert run.result == ("fallback" if nesting == "step" else ["fallback"])


async def test_worker_that_lost_its_run_stops_retrying_the_step() -> None:
    calls: list[int] = []

    class Charge(Workflow):
        name = "retry.lost"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            async def charge() -> None:
                calls.append(1)
                await manager.cancel(ctx.run_id)
                token = ctx.run.lease_token or ""
                await manager.store.renew_lease(ctx.run_id, token, lease_seconds=0)
                await manager.retry(ctx.run_id)
                raise ConnectionError("down")

            await ctx.step("charge", charge, tries=5)

    manager = WorkflowManager(workflows=(Charge,))
    run_id = await manager.start(Charge)
    await manager.run_once(run_id)
    assert len(calls) == 1
    assert (await manager.status(run_id)).status == "pending"


async def test_parallel_branches_record_inside_a_shared_test_transaction(tmp_path: Path) -> None:
    class Both(Workflow):
        name = "retry.both"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return await ctx.parallel(*(lambda n=n: n for n in range(5)))

    env = read_testing_env(
        {
            "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'parallel.db'}",
            "WORKFLOW_STORE": "database",
        }
    )
    app = App(Options(env=env, workflows=(Both,), migrations=(workflows_migration(),)))
    async with TestClient(app), RefreshDatabase(app):
        run_id = await app.workflows.start(Both)
        await app.workflows.run_once(run_id)
        run = await app.workflows.status(run_id)
        assert (run.status, run.result) == ("completed", [0, 1, 2, 3, 4]), run.error


# --- Default store ---


async def test_store_defaults_to_the_database_outside_tests(tmp_path: Path) -> None:
    env = Env(
        {
            "APP_ENV": "production",
            "APP_KEY": "base64:" + "MTIzNDU2Nzg5MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTI=",
            "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'default.db'}",
        }
    )
    app = App(Options(env=env, workflows=(ChargeAndShip,)))
    try:
        assert isinstance(app.workflows.store, DatabaseWorkflowStore)
    finally:
        await app.close()


async def test_store_defaults_to_memory_in_tests() -> None:
    app = App(Options(env=read_testing_env(), workflows=(ChargeAndShip,)))
    try:
        assert isinstance(app.workflows.store, MemoryWorkflowStore)
    finally:
        await app.close()
