"""Tests for karu.workflow: durable replay, timers, signals, children, fakes, CLI."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import karu
from karu import App, Options
from karu._internal.errors import StartupError
from karu.config.env import read_testing_env
from karu.queue import MemoryDriver, Worker
from karu.testing import TestClient
from karu.testing.contracts import contract_workflow_store
from karu.workflow import (
    DatabaseWorkflowStore,
    MemoryWorkflowStore,
    Workflow,
    WorkflowCancelledError,
    WorkflowContext,
    WorkflowError,
    WorkflowTimeoutError,
    workflows_migration,
)


async def _make_workflow_app(
    tmp_path: Path,
    store_kind: str,
    workflows: tuple[type[Any], ...],
    *,
    register_hook: Any = None,
) -> tuple[App, MemoryDriver]:
    db_path = tmp_path / f"wf_{store_kind}.db"
    env_overrides = {
        "DB_URL": f"sqlite+aiosqlite:///{db_path}",
        "QUEUE_DRIVER": "memory",
        "WORKFLOW_STORE": store_kind,
    }
    mem_driver = MemoryDriver()
    app = App(
        Options(
            env=read_testing_env(env_overrides),
            migrations=(workflows_migration(),) if store_kind == "database" else (),
            workflows=workflows,
            queue_connections={"memory": mem_driver},
            register=register_hook,
        )
    )
    if store_kind == "database":
        await app.migrator().run()
    return app, mem_driver


async def _drain_worker(app: App, *, queues: tuple[str, ...] = ("default",)) -> int:
    worker = Worker(app.queue, queues=queues, stop_when_empty=True, log_jobs=False)
    return await worker.run()


async def test_workflow_store_contract_memory() -> None:
    await contract_workflow_store(MemoryWorkflowStore())


async def test_workflow_store_contract_database_sqlite(tmp_path: Path) -> None:
    db_path = tmp_path / "wf_contract.db"
    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{db_path}"}),
            migrations=(workflows_migration(),),
        )
    )
    try:
        await app.migrator().run()
        await contract_workflow_store(DatabaseWorkflowStore(app.db))
    finally:
        await app.close()


@pytest.mark.integration
async def test_workflow_store_contract_database_postgres(pg_schema_url: str) -> None:
    app = App(
        Options(
            env=read_testing_env({"DB_URL": pg_schema_url}),
            migrations=(workflows_migration(),),
        )
    )
    try:
        await app.migrator().run()
        await contract_workflow_store(DatabaseWorkflowStore(app.db))
    finally:
        await app.close()


@pytest.mark.integration
async def test_workflow_replay_signal_and_cancel_postgres(pg_schema_url: str) -> None:
    step_calls = 0

    class ApprovalOrderWorkflow(Workflow):
        name = "pg.approval_order"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            nonlocal step_calls

            def _reserve() -> str:
                nonlocal step_calls
                step_calls += 1
                return f"res-{payload['order_id']}-{step_calls}"

            reservation = await ctx.step("reserve", _reserve)
            decision = await ctx.wait_for_signal("decision")
            return {"reservation": reservation, "decision": decision}

    mem_drv = MemoryDriver()
    app = App(
        Options(
            env=read_testing_env(
                {
                    "DB_URL": pg_schema_url,
                    "QUEUE_DRIVER": "memory",
                    "WORKFLOW_STORE": "database",
                }
            ),
            migrations=(workflows_migration(),),
            workflows=(ApprovalOrderWorkflow,),
            queue_connections={"memory": mem_drv},
        )
    )
    try:
        await app.migrator().run()
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                # 1. Replay + signal path on Postgres (ON CONFLICT DO NOTHING & UPDATE RETURNING)
                run_id = await karu.workflow.start(ApprovalOrderWorkflow, {"order_id": 7})
                await _drain_worker(app)
                waiting = await karu.workflow.status(run_id)
                assert waiting.status == "waiting"
                assert waiting.waiting_signal == "decision"
                assert step_calls == 1

                await karu.workflow.signal(run_id, "decision", {"approved": True})
                await _drain_worker(app)
                done = await karu.workflow.status(run_id)
                assert done.status == "completed"
                assert step_calls == 1  # replayed from Postgres event log
                assert done.result == {"reservation": "res-7-1", "decision": {"approved": True}}

                # 2. Cancel path on Postgres
                cancel_id = await karu.workflow.start(ApprovalOrderWorkflow, {"order_id": 8})
                await _drain_worker(app)
                assert (await karu.workflow.status(cancel_id)).status == "waiting"
                await karu.workflow.cancel(cancel_id)
                cancelled = await karu.workflow.status(cancel_id)
                assert cancelled.status == "cancelled"
    finally:
        await app.close()


@pytest.mark.parametrize("store_kind", ["memory", "database"])
async def test_workflow_deterministic_replay_after_crash(tmp_path: Path, store_kind: str) -> None:
    charge_calls = 0
    ship_attempts = 0
    seen_timestamps: list[str] = []
    seen_uuids: list[str] = []

    class OrderWorkflow(Workflow):
        name = "orders.fulfill"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            nonlocal charge_calls, ship_attempts
            started_at = await ctx.now()
            trace_id = await ctx.uuid()
            seen_timestamps.append(started_at.isoformat())
            seen_uuids.append(trace_id)

            async def _charge() -> dict[str, Any]:
                nonlocal charge_calls
                charge_calls += 1
                return {"charged": payload["amount"], "tx": f"tx-{charge_calls}"}

            receipt = await ctx.step("charge", _charge)

            async def _ship() -> dict[str, Any]:
                nonlocal ship_attempts
                ship_attempts += 1
                if ship_attempts == 1:
                    raise RuntimeError("carrier outage")
                return {"tracking": "TRK-999"}

            shipment = await ctx.step("ship", _ship)
            return {
                "tx": receipt["tx"],
                "tracking": shipment["tracking"],
                "trace_id": trace_id,
                "started_at": started_at.isoformat(),
            }

    app, mem_drv = await _make_workflow_app(tmp_path, store_kind, (OrderWorkflow,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                run_id = await karu.workflow.start(OrderWorkflow, {"amount": 99})
                await _drain_worker(app)

                failed = await karu.workflow.status(run_id)
                assert failed.status == "failed"
                assert "carrier outage" in (failed.error or "")
                assert charge_calls == 1
                assert ship_attempts == 1

                # Advance clock to prove ctx.now() replays original timestamp, not new clock
                client.travel(timedelta(hours=2))

                await karu.workflow.retry(run_id)
                await _drain_worker(app)

                done = await karu.workflow.status(run_id)
                assert done.status == "completed"
                assert charge_calls == 1  # side effect was NOT re-executed
                assert ship_attempts == 2
                assert len(seen_timestamps) == 2
                assert seen_timestamps[0] == seen_timestamps[1]
                assert len(seen_uuids) == 2
                assert seen_uuids[0] == seen_uuids[1]
                assert done.result == {
                    "tx": "tx-1",
                    "tracking": "TRK-999",
                    "trace_id": seen_uuids[0],
                    "started_at": seen_timestamps[0],
                }
                events = await karu.workflow.history(run_id)
                assert [(e.kind, e.key) for e in events] == [
                    ("now", "now:1"),
                    ("uuid", "uuid:1"),
                    ("step", "charge"),
                    ("step_failed", "ship #1"),
                    ("run_failed", failed.lease_token),
                    ("retried", failed.lease_token),
                    ("step", "ship"),
                ]
    finally:
        await app.close()


@pytest.mark.parametrize("store_kind", ["memory", "database"])
async def test_workflow_sleep_suspends_and_resumes_after_clock_travel(
    tmp_path: Path, store_kind: str
) -> None:
    before_calls = 0
    after_calls = 0

    class ReminderWorkflow(Workflow):
        name = "reminders.send"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            nonlocal before_calls, after_calls

            def _before() -> str:
                nonlocal before_calls
                before_calls += 1
                return f"queued:{payload['user']}"

            tag = await ctx.step("before", _before)
            await ctx.sleep(timedelta(minutes=10))

            def _after() -> str:
                nonlocal after_calls
                after_calls += 1
                return f"sent:{tag}"

            return await ctx.step("after", _after)

    app, mem_drv = await _make_workflow_app(tmp_path, store_kind, (ReminderWorkflow,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                run_id = await karu.workflow.start(ReminderWorkflow, {"user": "ana"})
                await _drain_worker(app)

                waiting = await karu.workflow.status(run_id)
                assert waiting.status == "waiting"
                assert waiting.wake_at is not None
                assert before_calls == 1
                assert after_calls == 0

                client.travel(timedelta(minutes=5))
                await _drain_worker(app)
                still_waiting = await karu.workflow.status(run_id)
                assert still_waiting.status == "waiting"
                assert after_calls == 0

                client.travel(timedelta(minutes=6))
                await _drain_worker(app)
                completed = await karu.workflow.status(run_id)
                assert completed.status == "completed"
                assert completed.result == "sent:queued:ana"
                assert before_calls == 1
                assert after_calls == 1
    finally:
        await app.close()


@pytest.mark.parametrize("store_kind", ["memory", "database"])
async def test_workflow_wait_for_signal_and_timeout(tmp_path: Path, store_kind: str) -> None:
    class ApprovalWorkflow(Workflow):
        name = "approvals.review"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            try:
                decision = await ctx.wait_for_signal("decision", timeout=timedelta(minutes=5))
            except WorkflowTimeoutError:
                return {"doc": payload["doc"], "outcome": "timed_out"}
            return {"doc": payload["doc"], "outcome": decision["status"]}

    app, mem_drv = await _make_workflow_app(tmp_path, store_kind, (ApprovalWorkflow,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                # 1. Signal received before timeout
                rid_ok = await karu.workflow.start(ApprovalWorkflow, {"doc": "d1"})
                await _drain_worker(app)
                waiting = await karu.workflow.status(rid_ok)
                assert waiting.status == "waiting"
                assert waiting.waiting_signal == "decision"

                await karu.workflow.signal(rid_ok, "decision", {"status": "approved"})
                await _drain_worker(app)
                done_ok = await karu.workflow.status(rid_ok)
                assert done_ok.status == "completed"
                assert done_ok.result == {"doc": "d1", "outcome": "approved"}

                # 2. Signal times out after clock travel
                rid_to = await karu.workflow.start(ApprovalWorkflow, {"doc": "d2"})
                await _drain_worker(app)
                assert (await karu.workflow.status(rid_to)).status == "waiting"

                client.travel(timedelta(minutes=6))
                await _drain_worker(app)
                done_to = await karu.workflow.status(rid_to)
                assert done_to.status == "completed"
                assert done_to.result == {"doc": "d2", "outcome": "timed_out"}
    finally:
        await app.close()


@pytest.mark.parametrize("store_kind", ["memory", "database"])
async def test_workflow_child_and_parent_wakeup(tmp_path: Path, store_kind: str) -> None:
    class DoubleWorkflow(Workflow):
        name = "math.double"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            if payload.get("fail"):
                raise ValueError("child boom")
            return await ctx.step("calc", lambda: int(payload["n"]) * 2)

    class ParentWorkflow(Workflow):
        name = "math.parent"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            doubled = await ctx.child(
                DoubleWorkflow, {"n": payload["n"], "fail": payload.get("fail", False)}
            )
            return {"answer": doubled + 1}

    app, mem_drv = await _make_workflow_app(tmp_path, store_kind, (DoubleWorkflow, ParentWorkflow))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                parent_id = await karu.workflow.start(ParentWorkflow, {"n": 21})
                await _drain_worker(app)
                parent_run = await karu.workflow.status(parent_id)
                assert parent_run.status == "completed"
                assert parent_run.result == {"answer": 43}

                # Child failure wakes parent and fails parent with WorkflowError
                bad_parent_id = await karu.workflow.start(ParentWorkflow, {"n": 5, "fail": True})
                await _drain_worker(app)
                bad_parent = await karu.workflow.status(bad_parent_id)
                assert bad_parent.status == "failed"
                assert "child boom" in (bad_parent.error or "")
    finally:
        await app.close()


async def test_workflow_registrar_cancel_fake_and_cli_commands(tmp_path: Path) -> None:
    class WaitWorkflow(Workflow):
        name = "ops.wait"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            _ = payload
            val = await ctx.wait_for_signal("go")
            return {"got": val}

    class OtherWorkflow(Workflow):
        name = "ops.other"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return payload

    # Duplicate workflow names fail fast at boot
    class DupWait(Workflow):
        name = "ops.wait"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return payload

    with pytest.raises(StartupError, match="Duplicate workflow name"):
        App(Options(env=read_testing_env(), workflows=(WaitWorkflow, DupWait)))

    app, mem_drv = await _make_workflow_app(
        tmp_path,
        "memory",
        (),
        register_hook=lambda r: r.workflow(WaitWorkflow, OtherWorkflow),
    )
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock

            # WorkflowFake assertions
            with client.fake_workflows() as wf_fake:
                async with client.scope():
                    fake_id = await karu.workflow.start(WaitWorkflow, {"k": "v"})
                    await karu.workflow.signal(fake_id, "go", {"ok": True})
                    await karu.workflow.cancel(fake_id)

                wf_fake.assert_count(1)
                wf_fake.assert_started(WaitWorkflow, predicate=lambda p: p["k"] == "v", times=1)
                wf_fake.assert_not_started(OtherWorkflow)
                wf_fake.assert_signaled(fake_id, "go", predicate=lambda p: p["ok"] is True)
                wf_fake.assert_cancelled(fake_id)

            # Real run + CLI commands: list, inspect, cancel, retry
            async with client.scope():
                run_id = await karu.workflow.start(WaitWorkflow, {"job": 1})
                await _drain_worker(app)

            cmd = client.command()
            res_list = await cmd.run("workflow:list", "--status=waiting", "--limit=10")
            assert res_list.exit_code == 0, res_list.output
            assert run_id in res_list.output
            assert "ops.wait" in res_list.output

            res_inspect = await cmd.run("workflow:inspect", run_id)
            assert res_inspect.exit_code == 0, res_inspect.output
            assert run_id in res_inspect.output
            assert "waiting" in res_inspect.output

            res_cancel = await cmd.run("workflow:cancel", run_id)
            assert res_cancel.exit_code == 0, res_cancel.output
            assert "cancelled" in res_cancel.output

            res_retry = await cmd.run("workflow:retry", run_id)
            assert res_retry.exit_code == 0, res_retry.output
            assert "re-queued" in res_retry.output

            # Error path for missing run
            res_missing = await cmd.run("workflow:inspect", "does-not-exist")
            assert res_missing.exit_code == 1
    finally:
        await app.close()


async def test_workflow_cancel_wakes_waiting_parent() -> None:
    class SlowChild(Workflow):
        name = "child.slow"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return await ctx.wait_for_signal("never")

    class WaitParent(Workflow):
        name = "parent.wait"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            try:
                await ctx.child(SlowChild)
            except WorkflowCancelledError:
                return "child_cancelled"
            except WorkflowError:
                return "child_failed"
            return "ok"

    mem_drv = MemoryDriver()
    app = App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "memory"}),
            workflows=(SlowChild, WaitParent),
            queue_connections={"memory": mem_drv},
        )
    )
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                parent_id = await karu.workflow.start(WaitParent)
                await _drain_worker(app)
                assert (await karu.workflow.status(parent_id)).status == "waiting"

                runs = await karu.workflow.list_runs()
                child_run = next(r for r in runs if r.parent_run_id == parent_id)
                await karu.workflow.cancel(child_run.id)
                await _drain_worker(app)

                parent_done = await karu.workflow.status(parent_id)
                assert parent_done.status == "completed"
                assert parent_done.result == "child_cancelled"
    finally:
        await app.close()


async def test_workflow_repeated_signal_name_without_explicit_key(tmp_path: Path) -> None:
    class TwoStageApproval(Workflow):
        name = "approval.two_stage"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            first = await ctx.wait_for_signal("step")
            second = await ctx.wait_for_signal("step")
            return {"first": first, "second": second}

    app, mem_drv = await _make_workflow_app(tmp_path, "memory", (TwoStageApproval,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                run_id = await karu.workflow.start(TwoStageApproval)
                await _drain_worker(app)
                assert (await karu.workflow.status(run_id)).status == "waiting"

                await karu.workflow.signal(run_id, "step", {"n": 1})
                await _drain_worker(app)
                mid = await karu.workflow.status(run_id)
                assert mid.status == "waiting"
                assert mid.waiting_signal == "step"

                await karu.workflow.signal(run_id, "step", {"n": 2})
                await _drain_worker(app)
                done = await karu.workflow.status(run_id)
                assert done.status == "completed"
                assert done.result == {"first": {"n": 1}, "second": {"n": 2}}
    finally:
        await app.close()


@pytest.mark.parametrize("with_timeout", [False, True])
async def test_workflow_signal_race_during_suspension_wakes_immediately(
    tmp_path: Path, with_timeout: bool
) -> None:
    class WaitSig(Workflow):
        name = "race.wait_sig"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            val = await ctx.wait_for_signal(
                "go", timeout=timedelta(minutes=30) if with_timeout else None
            )
            return {"got": val}

    app, mem_drv = await _make_workflow_app(tmp_path, "memory", (WaitSig,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                store = app.workflows.store
                orig_consume = store.consume_signal
                injected = False

                async def _racing_consume(
                    run_id: str, name: str, **kwargs: Any
                ) -> tuple[bool, Any]:
                    nonlocal injected
                    found, val = await orig_consume(run_id, name, **kwargs)
                    if not found and not injected:
                        injected = True
                        # Signal arrives after consume_signal returns False while run is "running"
                        await karu.workflow.signal(run_id, name, {"raced": True})
                    return found, val

                store.consume_signal = _racing_consume  # type: ignore[method-assign]
                run_id = await karu.workflow.start(WaitSig)
                await _drain_worker(app)

                done = await karu.workflow.status(run_id)
                assert done.status == "completed"
                assert done.result == {"got": {"raced": True}}
    finally:
        await app.close()


@pytest.mark.parametrize("suspend_after_cancel", [False, True])
async def test_workflow_cancel_in_flight_not_overwritten(
    tmp_path: Path, suspend_after_cancel: bool
) -> None:
    class InFlightCancel(Workflow):
        name = "race.inflight_cancel"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            async def _cancel_self() -> str:
                await karu.workflow.cancel(ctx.run_id)
                return "done"

            await ctx.step("self_cancel", _cancel_self)
            if suspend_after_cancel:
                await ctx.sleep(timedelta(seconds=30))
            return {"should": "not_overwrite"}

    app, mem_drv = await _make_workflow_app(tmp_path, "memory", (InFlightCancel,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                run_id = await karu.workflow.start(InFlightCancel)
                await _drain_worker(app)

                final = await karu.workflow.status(run_id)
                assert final.status == "cancelled"
                assert final.result is None
                assert await mem_drv.size("default") == 0
    finally:
        await app.close()


@pytest.mark.parametrize("failure_mode", ["init", "non_json_result"])
async def test_workflow_init_and_serialization_errors_mark_failed_and_wake_parent(
    tmp_path: Path, failure_mode: str
) -> None:
    class BadInitChild(Workflow):
        name = "bad.init"

        def __init__(self) -> None:
            raise RuntimeError("boom in __init__")

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return "never"

    class NonJsonChild(Workflow):
        name = "bad.json"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return object()

    child_cls = BadInitChild if failure_mode == "init" else NonJsonChild

    class Parent(Workflow):
        name = "bad.parent"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            try:
                await ctx.child(child_cls)
            except WorkflowError as exc:
                return {"caught": str(exc)}
            return {"caught": None}

    app, mem_drv = await _make_workflow_app(
        tmp_path, "memory", (BadInitChild, NonJsonChild, Parent)
    )
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                parent_id = await karu.workflow.start(Parent)
                await _drain_worker(app)

                parent_done = await karu.workflow.status(parent_id)
                assert parent_done.status == "completed"
                assert parent_done.result["caught"] is not None

                runs = await karu.workflow.list_runs()
                child_run = next(r for r in runs if r.parent_run_id == parent_id)
                assert child_run.status == "failed"
                assert child_run.error is not None
    finally:
        await app.close()


async def test_workflow_validation_and_cli_error_boundaries(tmp_path: Path) -> None:
    class ValidationWf(Workflow):
        name = "boundary.val"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            mode = payload["mode"]
            if mode == "empty_step":
                await ctx.step("   ", lambda: 1)
            elif mode == "neg_sleep":
                await ctx.sleep(-1.0)
            elif mode == "nan_sleep":
                await ctx.sleep(float("nan"))
            elif mode == "bool_sleep":
                await ctx.sleep(True)
            elif mode == "empty_signal":
                await ctx.wait_for_signal(" ")
            elif mode == "neg_timeout":
                await ctx.wait_for_signal("ok", timeout=-5.0)
            return "ok"

    app, mem_drv = await _make_workflow_app(tmp_path, "memory", (ValidationWf,))
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                for mode in (
                    "empty_step",
                    "neg_sleep",
                    "nan_sleep",
                    "bool_sleep",
                    "empty_signal",
                    "neg_timeout",
                ):
                    rid = await karu.workflow.start(ValidationWf, {"mode": mode})
                    await _drain_worker(app)
                    run = await karu.workflow.status(rid)
                    assert run.status == "failed", f"expected failed for mode={mode}"
                    assert run.error is not None and "ValueError" in run.error

                # retry() on completed run raises WorkflowError
                ok_id = await karu.workflow.start(ValidationWf, {"mode": "ok"})
                await _drain_worker(app)
                assert (await karu.workflow.status(ok_id)).status == "completed"
                with pytest.raises(WorkflowError, match="is 'completed' and can't be retried"):
                    await karu.workflow.retry(ok_id)

                # workflow:list invalid CLI flags
                cmd = client.command()
                res_bad_status = await cmd.run("workflow:list", "--status=bogus")
                assert res_bad_status.exit_code == 2
                res_zero_limit = await cmd.run("workflow:list", "--limit=0")
                assert res_zero_limit.exit_code == 2
                res_nan_limit = await cmd.run("workflow:list", "--limit=abc")
                assert res_nan_limit.exit_code == 2
    finally:
        await app.close()


async def test_workflow_cancel_reason_and_fake(tmp_path: Path) -> None:
    from karu.workflow.events import RunCancelled

    class Waiter(Workflow):
        name = "cancel.reason_waiter"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            await ctx.wait_for_signal("go")
            return "ok"

    seen: list[RunCancelled] = []
    app, mem_drv = await _make_workflow_app(tmp_path, "memory", (Waiter,))
    app.events.listen(RunCancelled, seen.append)
    try:
        async with TestClient(app) as client:
            mem_drv._clock = app.clock
            async with client.scope():
                run_id = await karu.workflow.start(Waiter)
                cancelled = await karu.workflow.cancel(run_id, reason="superseded by v2")
                assert cancelled.status == "cancelled"
                assert cancelled.error == "superseded by v2"
                assert len(seen) == 1
                assert seen[0].run_id == run_id
                assert seen[0].reason == "superseded by v2"

            with client.fake_workflows() as wf_fake:
                async with client.scope():
                    fake_id = await karu.workflow.start(Waiter)
                    fake_cancelled = await karu.workflow.cancel(fake_id, reason="user abort")
                    assert fake_cancelled.error == "user abort"
                    unknown = await karu.workflow.cancel("ghost-run", "stale")
                    assert unknown.error == "stale"
                wf_fake.assert_cancelled(fake_id, reason="user abort")
                wf_fake.assert_cancelled("ghost-run", reason="stale")
                with pytest.raises(AssertionError, match="with reason 'other'"):
                    wf_fake.assert_cancelled(fake_id, reason="other")
    finally:
        await app.close()
