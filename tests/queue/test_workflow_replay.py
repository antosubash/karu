"""Workflow turns take the same path on every replay, whatever fails, waits or is cancelled."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, TypeAdapter
from sqlalchemy.exc import DBAPIError

import karu
from karu import App, Options, db
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.queue import MemoryDriver, Worker
from karu.testing import TestClient
from karu.workflow import (
    RunCancelled,
    StepFailedError,
    Workflow,
    WorkflowCancelledError,
    WorkflowContext,
    WorkflowError,
    WorkflowRun,
    WorkflowTimeoutError,
    workflows_migration,
)
from karu.workflow.manager import WorkflowManager
from karu.workflow.tokens import sign_claim_token

type Body = Callable[[WorkflowContext, dict[str, Any]], Awaitable[Any]]


class Harness:
    """Runs workflow bodies on a real worker, with a clock the test can move."""

    def __init__(self, client: TestClient, queue: MemoryDriver) -> None:
        self.client = client
        self.queue = queue
        self.calls: list[str] = []

    @property
    def manager(self) -> Any:
        return self.client.app.workflows

    def call(self, name: str, *errors: Exception | None) -> Callable[[], str]:
        """A step function that notes each call and raises ``errors`` in turn before it works."""
        left = list(errors)

        def _fn() -> str:
            self.calls.append(name)
            if left and (error := left.pop(0)) is not None:
                raise error
            return name

        return _fn

    async def start(self, body: Body, payload: dict[str, Any] | None = None) -> str:
        self.define("replay.main", body)
        return await karu.workflow.start("replay.main", payload)

    def define(self, workflow_name: str, body: Body) -> None:
        class Defined(Workflow):
            name = workflow_name

            async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
                return await body(ctx, payload)

        self.manager.register(Defined)

    async def work(self, *, later: float = 0) -> None:
        self.client.travel(timedelta(seconds=later))
        await Worker(self.client.app.queue, stop_when_empty=True, log_jobs=False).run()

    async def status(self, run_id: str) -> WorkflowRun:
        return await karu.workflow.status(run_id)


@asynccontextmanager
async def _harness(
    db_url: str, store_kind: str, *, driver: str = "memory"
) -> AsyncGenerator[Harness]:
    queue = MemoryDriver()
    env = {
        "APP_KEY": generate_key(),
        "DB_URL": db_url,
        "QUEUE_DRIVER": driver,
        "WORKFLOW_STORE": store_kind,
    }
    app = App(
        Options(
            env=read_testing_env(env),
            migrations=(workflows_migration(),),
            queue_connections={"memory": queue},
        )
    )
    try:
        await app.migrator().run()
        async with TestClient(app) as client:
            queue._clock = app.clock
            async with client.scope():
                yield Harness(client, queue)
    finally:
        await app.close()


def _sqlite(tmp_path: Path) -> str:
    return f"sqlite+aiosqlite:///{tmp_path / 'replay.db'}"


@pytest.fixture(params=["memory", "database"])
async def flow(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncGenerator[Harness]:
    async with _harness(_sqlite(tmp_path), request.param) as harness:
        yield harness


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


def _child_failing(flow: Harness, *, times: int) -> Body:
    work = flow.call("child", *[OSError("down")] * times)

    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return work()

    return child


# --- Suspension can't be caught ---


@pytest.mark.parametrize("catch", [Exception, BaseException])
async def test_catching_errors_around_a_wait_still_waits(
    flow: Harness, catch: type[BaseException]
) -> None:
    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.sleep(60)
        return "shipped"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            return await ctx.child("replay.child")
        except catch:
            return await ctx.step("refund", flow.call("refund"))

    flow.define("replay.child", child)
    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "waiting"
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == "shipped"
    assert flow.calls == []


async def test_waiting_inside_a_task_group_suspends_the_step(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def grouped() -> str:
            async with asyncio.TaskGroup() as group:
                group.create_task(ctx.sleep(60))
            return "done"

        return await ctx.step("grouped", grouped, tries=2)

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "waiting"
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == "done"


# --- Names inside a step ---


async def test_operations_inside_a_step_do_not_shift_later_ones(flow: Harness) -> None:
    seen: list[Any] = []

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def inner() -> str:
            await ctx.sleep(10)
            return await ctx.uuid()

        in_step = await ctx.step("inner", inner)
        seen.append((in_step, await ctx.uuid()))
        await ctx.sleep(3600)
        return "slept"

    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=11)
    await karu.workflow.retry(run_id)  # one more turn, long before the hour is over
    await flow.work(later=100)
    assert (await flow.status(run_id)).status == "waiting"
    assert len(seen) == 2 and seen[0] == seen[1]
    assert seen[0][0] != seen[0][1]
    await flow.work(later=3600)
    assert (await flow.status(run_id)).result == "slept"


async def test_a_step_named_like_a_nested_one_is_another_step(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def outer() -> Any:
            return await ctx.step("b", flow.call("nested"))

        return [await ctx.step("a", outer), await ctx.step("a > b", flow.call("plain"))]

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == ["nested", "plain"]


# --- Failures are part of the history ---


async def test_a_handled_failure_is_replayed_and_not_run_again(flow: Harness) -> None:
    errors: list[tuple[str, str]] = []
    charge = flow.call("charge", RuntimeError("declined"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            paid = await ctx.step("charge", charge)
        except StepFailedError as exc:
            errors.append((exc.step, exc.error))
            paid = await ctx.step("fallback", flow.call("fallback"))
        await ctx.sleep(60)
        return paid

    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == "fallback"
    assert flow.calls == ["charge", "fallback"]
    assert errors == [("charge", "RuntimeError: declined")] * 2


async def test_a_failed_branch_is_replayed_without_running_any_branch(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        with contextlib.suppress(StepFailedError):
            await ctx.parallel(
                ("a", flow.call("a")), ("b", flow.call("b", OSError("down"), OSError("down")))
            )
        await ctx.sleep(60)
        return "went on"

    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == "went on"
    assert sorted(flow.calls) in (["a", "b"], ["b"])  # "b" may cancel "a" before it starts


async def test_retry_runs_failed_steps_again_each_time(flow: Harness) -> None:
    down = OSError("down")
    charge = flow.call("charge", down, down, down, down)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.step("before", flow.call("before"))
        return await ctx.step("charge", charge, tries=2)

    run_id = await flow.start(body)
    await flow.work()
    for _ in range(2):
        assert (await flow.status(run_id)).status == "failed"
        await karu.workflow.retry(run_id)
        await flow.work()
    assert (await flow.status(run_id)).result == "charge"
    assert flow.calls == ["before", *["charge"] * 5]


async def test_an_outer_try_runs_a_failed_inner_step_again(flow: Harness) -> None:
    inner = flow.call("inner", OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def outer() -> Any:
            await ctx.step("done", flow.call("done"))
            return await ctx.step("inner", inner)

        return await ctx.step("outer", outer, tries=2)

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == "inner"
    assert flow.calls == ["done", "inner", "inner"]


async def test_a_fatal_inner_step_is_not_tried_again_by_its_outer_step(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        def decline() -> None:
            flow.calls.append("decline")
            ctx.fatal("declined")

        return await ctx.step("outer", lambda: ctx.step("inner", decline), tries=3)

    run_id = await flow.start(body)
    await flow.work()
    assert "declined" in ((await flow.status(run_id)).error or "")
    assert flow.calls == ["decline"]


async def test_a_result_that_is_not_json_fails_the_step_once(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        def bad() -> object:
            flow.calls.append("bad")
            return object()

        return await ctx.step("bad", bad, tries=3)

    run_id = await flow.start(body)
    await flow.work()
    assert "can't be saved as JSON" in ((await flow.status(run_id)).error or "")
    assert flow.calls == ["bad"]


async def test_a_step_that_failed_and_then_worked_replays_both(flow: Harness) -> None:
    send = flow.call("send", OSError("down"), OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        naps = 0
        while True:
            try:
                await ctx.step("send", send)
                break
            except StepFailedError:
                naps += 1
                await ctx.sleep(60)
        await ctx.sleep(3600)
        return naps

    run_id = await flow.start(body)
    for later in (0, 61, 61, 100):
        await flow.work(later=later)
        assert (await flow.status(run_id)).status == "waiting"
    await flow.work(later=3600)
    assert (await flow.status(run_id)).result == 2
    assert flow.calls == ["send"] * 3


async def test_fatal_is_found_inside_a_task_group(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        def decline() -> None:
            flow.calls.append("decline")
            ctx.fatal("declined")

        async def grouped() -> None:
            async with asyncio.TaskGroup() as group:
                group.create_task(ctx.step("inner", decline))

        await ctx.step("outer", grouped, tries=3)

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    assert flow.calls == ["decline"]


# --- Backoff ---


async def test_a_long_backoff_frees_the_worker_and_keeps_count(flow: Harness) -> None:
    down = OSError("down")

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.step("api", api, tries=3, backoff=[3600, 7200])

    api = flow.call("api", down, down, down)
    run_id = await flow.start(body)
    await flow.work()
    assert flow.calls == ["api"]
    assert (await flow.status(run_id)).status == "waiting"
    await flow.work(later=3601)
    assert flow.calls == ["api"] * 2
    await flow.work(later=3601)
    assert flow.calls == ["api"] * 2
    await flow.work(later=3601)
    assert flow.calls == ["api"] * 3
    assert (await flow.status(run_id)).status == "failed"


async def test_a_turn_that_is_cut_off_does_not_repeat_the_first_tries(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.step("api", api, tries=2, backoff=0.5)

    api = flow.call("api", OSError("down"), OSError("down"))
    run_id = await flow.start(body)
    turn = asyncio.create_task(flow.manager.run_once(run_id))
    while not flow.calls or not await karu.workflow.history(run_id):
        await asyncio.sleep(0.01)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    await flow.work()
    assert flow.calls == ["api"] * 2
    assert (await flow.status(run_id)).status == "failed"


async def test_a_step_in_a_branch_can_back_off(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.parallel(lambda: ctx.step("api", api, tries=2, backoff=0.01))

    api = flow.call("api", OSError("down"))
    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == ["api"]


async def test_a_backoff_inside_a_step_does_not_repeat_the_outer_step(flow: Harness) -> None:
    flow.manager._lease_seconds = 0.3  # how often the wait looks at the clock
    inner = flow.call("inner", OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def outer() -> Any:
            flow.calls.append("outer")
            return await ctx.step("inner", inner, tries=2, backoff=3600)

        return await ctx.step("outer", outer)

    run_id = await flow.start(body)
    worker = asyncio.create_task(flow.work())
    async with asyncio.timeout(5):
        while not [ev for ev in await karu.workflow.history(run_id) if ev.kind == "step_failed"]:
            await asyncio.sleep(0.01)
    flow.client.travel(timedelta(seconds=3601))
    await worker
    assert (await flow.status(run_id)).result == "inner"
    assert flow.calls == ["outer", "inner", "inner"]


@pytest.mark.parametrize("group", ["gather", "task_group"])
async def test_a_backoff_waits_for_the_steps_next_to_it(flow: Harness, group: str) -> None:
    fail_once = flow.call("a", OSError("down"))

    async def first() -> str:
        await _until(lambda: "charge" in flow.calls)
        return fail_once()

    async def charge() -> str:
        flow.calls.append("charge")
        await asyncio.sleep(0.1)
        return "paid"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        flaky = ctx.step("a", first, tries=2, backoff=60)
        if group == "gather":
            return await asyncio.gather(flaky, ctx.step("b", charge))
        async with asyncio.TaskGroup() as tasks:
            both = [tasks.create_task(flaky), tasks.create_task(ctx.step("b", charge))]
        return [task.result() for task in both]

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "waiting"
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == ["a", "paid"]
    assert flow.calls == ["charge", "a", "a"]


async def test_outer_steps_that_suspend_side_by_side_do_not_block_each_other(
    flow: Harness,
) -> None:
    both_started = asyncio.Barrier(2)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        def nap(seconds: float) -> Callable[[], Awaitable[None]]:
            async def _nap() -> None:
                if len(flow.calls) < 2:
                    flow.calls.append("nap")
                    await both_started.wait()
                await ctx.sleep(seconds)

            return _nap

        await asyncio.gather(ctx.step("long", nap(3600)), ctx.step("short", nap(60)))
        return "rested"

    run_id = await flow.start(body)
    await asyncio.wait_for(flow.work(), 5)
    wake_at = (await flow.status(run_id)).wake_at
    assert wake_at is not None and wake_at - flow.manager._now() <= timedelta(seconds=60)
    await flow.work(later=61)
    await flow.work(later=3600)
    assert (await flow.status(run_id)).result == "rested"


# --- Cancelling and retrying ---


@pytest.mark.parametrize("next_work", ["step", "retry", "parallel", "child"])
async def test_cancel_lets_only_the_active_step_finish(flow: Harness, next_work: str) -> None:
    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return None

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def cancelled_meanwhile() -> str:
            flow.calls.append("one")
            await karu.workflow.cancel(ctx.run_id)
            if next_work == "retry":
                raise OSError("down")
            return "one"

        await ctx.step("one", cancelled_meanwhile, tries=2)
        if next_work == "step":
            await ctx.step("two", flow.call("two"))
        elif next_work == "parallel":
            await ctx.parallel(flow.call("two"))
        else:
            await ctx.child("replay.child")

    flow.define("replay.child", child)
    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "cancelled"
    assert flow.calls == ["one"]
    assert len(await karu.workflow.list_runs()) == 1
    kind = "step_failed" if next_work == "retry" else "step"
    assert [e.kind for e in await karu.workflow.history(run_id)] == [kind]


@pytest.mark.parametrize("ending", ["failed", "cancelled"])
async def test_retrying_a_parent_retries_the_child_it_failed_on(flow: Harness, ending: str) -> None:
    down = [True]

    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        if down[0]:
            raise OSError("down") if ending == "failed" else WorkflowCancelledError("no")
        return "shipped"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.child("replay.child")

    flow.define("replay.child", child)
    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == ending
    down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == "shipped"


async def test_retrying_only_the_child_does_not_change_the_parents_path(flow: Harness) -> None:
    down = [True]

    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        if down[0]:
            raise OSError("down")
        return "shipped"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            result = await ctx.child("replay.child")
        except WorkflowError:
            result = await ctx.step("refund", flow.call("refund"))
        await ctx.sleep(60)
        return result

    flow.define("replay.child", child)
    run_id = await flow.start(body)
    await flow.work()
    down[0] = False
    [child_run] = await karu.workflow.list_runs(workflow_name="replay.child")
    await karu.workflow.retry(child_run.id)
    await flow.work()
    assert (await flow.status(child_run.id)).result == "shipped"
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == "refund"


async def test_retry_keeps_failures_that_the_workflow_handled(flow: Harness) -> None:
    down = [True]
    charge = flow.call("charge", OSError("declined"))

    async def notify(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return "notified"

    async def ship(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        if down[0]:
            raise OSError("down")
        return "shipped"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            await ctx.step("charge", charge)
        except StepFailedError:
            await ctx.child("replay.notify")
        return await ctx.child("replay.ship")

    flow.define("replay.notify", notify)
    flow.define("replay.ship", ship)
    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == "shipped"
    assert flow.calls == ["charge"]


@pytest.mark.parametrize("wrap", [False, True])
async def test_retry_finds_the_failure_behind_another_error(flow: Harness, wrap: bool) -> None:
    down = [True]

    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        if down[0]:
            raise OSError("down")
        return "shipped"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def ship() -> Any:
            return await ctx.child("replay.child")

        try:
            return await ctx.step("ship", ship)
        except StepFailedError as exc:
            await ctx.sleep(60)  # the error is raised again in another turn
            if wrap:
                raise RuntimeError("order failed") from exc
            raise

    flow.define("replay.child", child)
    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=61)
    assert (await flow.status(run_id)).status == "failed"
    down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == "shipped"


async def test_a_run_that_timed_out_can_be_retried(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.wait_for_signal("ok", timeout=10)

    run_id = await flow.start(body)
    for _ in range(2):
        await flow.work()
        assert (await flow.status(run_id)).status == "waiting"
        await flow.work(later=11)
        assert "timed out" in ((await flow.status(run_id)).error or "")
        await karu.workflow.retry(run_id)
    await karu.workflow.signal(run_id, "ok", "yes")
    await flow.work()
    assert (await flow.status(run_id)).result == "yes"


async def test_a_child_that_changes_between_turns_is_refused(flow: Harness) -> None:
    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return "ok"

    names = ["replay.one", "replay.two"]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.child(names[0])

    for name in names:
        flow.define(name, child)
    run_id = await flow.start(body)
    await flow.manager.run_once(run_id)
    names.reverse()
    await flow.work()
    assert "same path" in ((await flow.status(run_id)).error or "")


async def test_a_wait_until_a_fixed_time_ends_on_time(flow: Harness) -> None:
    due = karu.dates.now() + timedelta(seconds=60)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.sleep(due - karu.dates.now(), key="due")
        try:
            await ctx.wait_for_signal("ok", timeout=due + timedelta(60) - karu.dates.now())
        except WorkflowTimeoutError:
            return "timed out"

    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=61)
    assert (await flow.status(run_id)).waiting_signal == "ok"
    await flow.work(later=timedelta(61).total_seconds())
    assert (await flow.status(run_id)).result == "timed out"


async def test_retry_does_not_undo_a_failure_that_was_handled_before_another_error(
    flow: Harness,
) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            await ctx.step("charge", flow.call("charge", OSError("declined")))
        except StepFailedError:
            await ctx.step("release", flow.call("release"))
            raise RuntimeError("order failed") from None
        return await ctx.step("ship", flow.call("ship"))

    run_id = await flow.start(body)
    await flow.work()
    await karu.workflow.retry(run_id)
    await flow.work()
    assert "order failed" in ((await flow.status(run_id)).error or "")
    assert flow.calls == ["charge", "release"]


async def test_retry_after_a_refused_group_keeps_a_failure_handled_in_an_earlier_turn(
    flow: Harness,
) -> None:
    deployed: list[str] = ["old"]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def main() -> Any:
            try:
                await ctx.step("pay", flow.call("pay", OSError("declined")))
            except StepFailedError:
                await ctx.step("refund", flow.call("refund"))
            return await ctx.wait_for_signal("ok")

        if deployed[-1] == "old":
            return await main()
        key = "note" if deployed[-1] == "keyed" else None
        _, answer = await asyncio.gather(ctx.parallel(flow.call("notify"), key=key), main())
        return answer

    run_id = await flow.start(body)
    await flow.work()
    deployed.append("broken")
    await karu.workflow.signal(run_id, "ok", "yes")
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    deployed.append("keyed")
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == "yes"
    assert flow.calls.count("pay") == 1


async def test_one_retry_runs_every_unfinished_branch_again(flow: Harness) -> None:
    both = asyncio.Barrier(2)
    down = [True]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        def branch(name: str) -> Callable[[], Awaitable[str]]:
            async def inner() -> str:
                flow.calls.append(name)
                if down[0]:
                    await both.wait()
                    raise OSError("down")
                return name

            async def nested() -> str:
                return await ctx.step("inner", inner)

            return nested if name == "b" else inner

        return await ctx.parallel(branch("a"), branch("b"))

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["a", "b"]
    assert sorted(flow.calls) == ["a", "a", "b", "b"]


@pytest.mark.parametrize("inside", ["step", "workflow"])
async def test_awaiting_something_cancelled_fails_the_run_and_not_the_worker(
    flow: Harness, inside: str
) -> None:
    async def cancelled() -> None:
        flow.calls.append("cancelled")
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        future.cancel()
        await future

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await (ctx.step("wait", cancelled, tries=2) if inside == "step" else cancelled())

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    assert len(flow.calls) == (2 if inside == "step" else 1)


async def test_a_run_cancelled_during_a_step_is_retried_only_after_it(flow: Harness) -> None:
    started, finish = asyncio.Event(), asyncio.Event()

    async def charge() -> str:
        flow.calls.append("charge")
        started.set()
        await finish.wait()
        return "paid"

    run_id = await flow.start(lambda ctx, payload: ctx.step("charge", charge))
    worker = asyncio.create_task(flow.work())
    await started.wait()
    await karu.workflow.cancel(run_id)
    with pytest.raises(WorkflowError, match="finishing its active step"):
        await karu.workflow.retry(run_id)
    finish.set()
    await worker
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == "paid"
    assert flow.calls == ["charge"]


@pytest.mark.parametrize("read", ["receive", "drain"])
@pytest.mark.parametrize("nested", [False, True])
async def test_retry_drops_a_signal_with_an_invalid_payload(
    flow: Harness, read: str, nested: bool
) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def numbers() -> Any:
            inbox = ctx.inbox("n", int)
            return await (inbox.receive() if read == "receive" else inbox.drain())

        return await (ctx.step("read", numbers) if nested else numbers())

    run_id = await flow.start(body)
    for payload in ("zzz", 5):
        await karu.workflow.signal(run_id, "n", payload)
    await flow.work()
    assert "valid" in ((await flow.status(run_id)).error or "")
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == (5 if read == "receive" else [5])


async def test_a_branch_cannot_start_a_child(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.parallel(lambda: ctx.child("replay.child"))

    flow.define("replay.child", _child_failing(flow, times=0))
    run_id = await flow.start(body)
    await flow.work()
    assert "cannot suspend" in ((await flow.status(run_id)).error or "")
    assert flow.calls == []


async def test_another_try_of_a_step_retries_the_child_inside_it(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def ship() -> Any:
            return await ctx.child("replay.child")

        return await ctx.step("ship", ship, tries=3)

    flow.define("replay.child", _child_failing(flow, times=2))
    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == "child"
    assert flow.calls == ["child"] * 3


async def test_cancel_lets_every_branch_finish_its_step(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def two_steps() -> Any:
            await ctx.step("first", flow.call("first"))
            await _until(lambda: "charge" in flow.calls)
            await karu.workflow.cancel(ctx.run_id)
            return await ctx.step("second", flow.call("second"))

        async def charge() -> str:
            flow.calls.append("charge")
            await asyncio.sleep(0.1)
            return "paid"

        return await ctx.parallel(two_steps, charge)

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "cancelled"
    events = await karu.workflow.history(run_id)
    assert "paid" in [event.decode_payload() for event in events]
    assert sorted(flow.calls) == ["charge", "first"]


async def test_cancel_ends_a_backoff_that_the_worker_waits_for(flow: Harness) -> None:
    flow.manager._lease_seconds = 0.3

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        api = flow.call("api", OSError("down"))
        return await ctx.parallel(lambda: ctx.step("api", api, tries=2, backoff=1800))

    run_id = await flow.start(body)
    worker = asyncio.create_task(flow.work())
    await _until(lambda: flow.calls == ["api"])
    await karu.workflow.cancel(run_id)
    await asyncio.wait_for(worker, 5)
    assert (await karu.workflow.retry(run_id)).status == "pending"


async def test_a_worker_that_dies_while_saving_a_failure_does_not_repeat_the_step(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    transition, broken = flow.manager.store.transition_status, [True]

    async def flaky(run_id: str, status: str, **kwargs: Any) -> Any:
        if status == "failed" and broken.pop():
            broken.append(False)
            raise ConnectionError("down")
        broken.append(False)
        return await transition(run_id, status, **kwargs)

    monkeypatch.setattr(flow.manager.store, "transition_status", flaky)
    charge = flow.call("charge", OSError("declined"))
    run_id = await flow.start(lambda ctx, payload: ctx.step("charge", charge))
    await flow.work()
    await flow.work(later=2)
    assert (await flow.status(run_id)).status == "failed"
    assert flow.calls == ["charge"]
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == "charge"


async def test_a_parent_waits_for_a_cancelled_child_to_finish_its_step(flow: Harness) -> None:
    started, finish = asyncio.Event(), asyncio.Event()

    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def charge() -> str:
            flow.calls.append("charge")
            started.set()
            await finish.wait()
            return "paid"

        return await ctx.step("charge", charge)

    flow.define("replay.child", child)
    run_id = await flow.start(lambda ctx, payload: ctx.child("replay.child"))
    worker = asyncio.create_task(flow.work())
    await started.wait()
    (child_run,) = await karu.workflow.list_runs(workflow_name="replay.child")
    await karu.workflow.cancel(child_run.id)
    await flow.manager.run_once(run_id)
    assert (await flow.status(run_id)).status == "cancelled"
    await karu.workflow.retry(run_id)
    await flow.manager.run_once(run_id)
    assert (await flow.status(run_id)).status == "waiting"
    finish.set()
    await worker
    await flow.work(later=61)
    await flow.work()
    assert (await flow.status(run_id)).result == "paid"
    assert flow.calls == ["charge"]


async def test_a_child_that_fails_again_after_its_own_retry_fails_the_parent(
    flow: Harness,
) -> None:
    flow.define("replay.child", _child_failing(flow, times=3))
    run_id = await flow.start(lambda ctx, payload: ctx.child("replay.child"))
    await flow.work()
    (child_run,) = await karu.workflow.list_runs(workflow_name="replay.child")
    flow.client.travel(timedelta(seconds=1))
    await karu.workflow.retry(child_run.id)
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    assert flow.calls == ["child"] * 2


async def test_retry_refuses_a_run_that_is_cancelled_at_that_moment(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = flow.manager.store
    run_id = await flow.start(lambda ctx, payload: ctx.step("charge", flow.call("charge")))
    original = store.get_run

    async def then_claimed_and_cancelled(wanted: str) -> Any:
        run = await original(wanted)
        monkeypatch.setattr(store, "get_run", original)
        await store.claim_run(wanted, expected_statuses=("pending",), lease_seconds=60)
        await flow.manager.cancel(wanted)
        return run

    monkeypatch.setattr(store, "get_run", then_claimed_and_cancelled)
    with pytest.raises(WorkflowError, match="changed while"):
        await karu.workflow.retry(run_id)


async def test_an_outer_try_keeps_an_inner_failure_that_was_handled(flow: Harness) -> None:
    charge = flow.call("charge", OSError("declined"))
    mail = flow.call("mail", OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def pay() -> str:
            try:
                await ctx.step("charge", charge)
            except StepFailedError:
                await ctx.step("invoice", flow.call("invoice"))
            return mail()

        return await ctx.step("pay", pay, tries=2)

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == "mail"
    assert flow.calls == ["charge", "invoice", "mail", "mail"]


@pytest.mark.parametrize("nested", [False, True])
async def test_nothing_goes_on_after_a_step_next_to_it_failed(flow: Harness, nested: bool) -> None:
    async def charge() -> str:
        flow.calls.append("charge")
        await asyncio.sleep(0.05)
        return "paid"

    fail_once = flow.call("fail", OSError("down"))

    async def fail() -> str:
        await _until(lambda: "charge" in flow.calls)
        return fail_once()

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def charge_and_ship() -> str:
            await ctx.step("charge", charge)
            return await ctx.step("ship", flow.call("ship"))

        async def both() -> Any:
            return await asyncio.gather(ctx.step("fail", fail), charge_and_ship())

        return await (ctx.step("both", both, tries=2) if nested else both())

    run_id = await flow.start(body)
    await flow.work()
    if not nested:
        assert (await flow.status(run_id)).status == "failed"
        assert flow.calls == ["charge", "fail"]
        await karu.workflow.retry(run_id)
        await flow.work()
    assert (await flow.status(run_id)).result == ["fail", "ship"]
    assert sorted(flow.calls) == ["charge", "fail", "fail", "ship"]


async def test_a_failure_next_to_a_wait_fails_the_run(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        started = asyncio.Event()

        async def charge() -> None:
            started.set()
            await asyncio.sleep(0.05)
            raise OSError("declined")

        async def approval() -> Any:
            if not ctx._history:
                await started.wait()
            return await ctx.wait_for_signal("approved")

        return await asyncio.gather(ctx.step("charge", charge), approval())

    run_id = await flow.start(body)
    await flow.work()
    assert "declined" in ((await flow.status(run_id)).error or "")


async def test_a_backoff_ends_while_the_clock_is_frozen(flow: Harness) -> None:
    flow.client.freeze_time()
    api = flow.call("api", OSError("down"))
    run_id = await flow.start(lambda ctx, payload: ctx.step("api", api, tries=2, backoff=0.1))
    await asyncio.wait_for(flow.work(), 5)
    assert (await flow.status(run_id)).result == "api"


async def test_a_signal_read_again_is_not_taken_for_another_one(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        inbox = ctx.inbox("n", int)
        return [await inbox.receive(key="n"), await inbox.receive(key="n #2")]

    run_id = await flow.start(body)
    for payload in ("zzz", 1, 2):
        await karu.workflow.signal(run_id, "n", payload)
    await flow.work()
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == [1, 2]


async def test_a_cancelled_parent_does_not_retry_its_child(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        if len(flow.calls) == 1:
            await karu.workflow.cancel(ctx.run_id)
        return await ctx.child("replay.child")

    flow.define("replay.child", _child_failing(flow, times=1))
    run_id = await flow.start(body)
    await flow.work()
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).status == "cancelled"
    assert flow.calls == ["child"]


async def _slow(name: str, flow: Harness) -> str:
    flow.calls.append(name)
    await asyncio.sleep(0.05)
    return name


async def test_a_step_next_to_a_wait_starts_before_it(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    renew = flow.manager.store.renew_lease

    async def slow_renew(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.05)
        return await renew(*args, **kwargs)

    monkeypatch.setattr(flow.manager.store, "renew_lease", slow_renew)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await asyncio.gather(ctx.sleep(60), ctx.step("x", lambda: _slow("x", flow)))

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "waiting"
    assert flow.calls == ["x"]
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == [None, "x"]


async def test_raising_an_old_failure_in_a_step_does_not_undo_it(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        caught: list[StepFailedError] = []

        def fallback() -> None:
            raise caught[0]

        for name, work in (("charge", flow.call("charge", OSError())), ("fallback", fallback)):
            try:
                await ctx.step(name, work)
            except StepFailedError as exc:
                caught.append(exc)
        await ctx.sleep(60)
        return len(caught)

    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == 2
    assert flow.calls == ["charge"]


@pytest.mark.parametrize("group", ["gather", "task_group"])
async def test_a_bug_next_to_a_wait_fails_the_run(flow: Harness, group: str) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def broken() -> None:
            await ctx.step("short", flow.call("short"))
            raise KeyError("bug")

        async def wait() -> None:
            await _until(lambda: "short" in flow.calls)
            await ctx.wait_for_signal("never")

        if group == "gather":
            await asyncio.gather(broken(), wait())
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(broken())
            tasks.create_task(wait())

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"


async def test_a_failure_next_to_a_wait_in_a_step_is_tried_again(flow: Harness) -> None:
    flaky = flow.call("flaky", OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def outer() -> str:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(ctx.step("inner", flaky))
                tasks.create_task(ctx.sleep(0.2))
            return "done"

        return await ctx.step("outer", outer, tries=3)

    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=1)
    await flow.work(later=1)
    assert (await flow.status(run_id)).result == "done"


async def test_one_retry_is_enough_for_steps_that_failed_side_by_side(flow: Harness) -> None:
    down = [True]
    together = asyncio.Barrier(2)

    async def work() -> str:
        if down[0]:
            await together.wait()
            raise OSError("down")
        return "ok"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await asyncio.gather(ctx.step("a", work), ctx.step("b", work))

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["ok", "ok"]


async def test_a_step_cut_off_by_a_failure_beside_it_is_not_saved_as_failed(flow: Harness) -> None:
    fail_once = flow.call("b", OSError("down"))

    async def fail() -> str:
        await _until(lambda: "a1" in flow.calls)
        return fail_once()

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def outer() -> str:
            await ctx.step("a1", lambda: _slow("a1", flow))
            return await ctx.step("a2", flow.call("a2"))

        return await asyncio.gather(ctx.step("a", outer), ctx.step("b", fail))

    run_id = await flow.start(body)
    await flow.work()
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["a2", "b"]
    assert sorted(flow.calls) == ["a1", "a2", "b", "b"]


async def test_retrying_a_parent_retries_a_child_that_failed_twice(flow: Harness) -> None:
    flow.define("replay.child", _child_failing(flow, times=2))
    run_id = await flow.start(lambda ctx, payload: ctx.child("replay.child"))
    await flow.work()
    (child_run,) = await karu.workflow.list_runs(workflow_name="replay.child")
    await karu.workflow.retry(child_run.id)
    await flow.work(later=1)
    await karu.workflow.retry(run_id)
    await flow.work(later=1)
    assert (await flow.status(run_id)).result == "child"


async def test_retry_finds_a_failure_in_a_branch_with_a_long_name(flow: Harness) -> None:
    down = [True]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        def inner() -> str:
            if down[0]:
                raise OSError("inner")
            return "inner"

        async def nested() -> str:
            try:
                return await ctx.step("i", inner)
            except StepFailedError:
                flow.calls.append("caught")
                await asyncio.Event().wait()
                raise

        async def other() -> str:
            if down[0]:
                await _until(lambda: "caught" in flow.calls)
                raise OSError("other")
            return "other"

        return await ctx.parallel(("n" * 240, nested), ("b", other))

    run_id = await flow.start(body)
    await flow.work()
    down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["inner", "other"]


async def test_a_listener_can_retry_a_run_whose_child_was_cancelled(flow: Harness) -> None:
    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.sleep(3600)
        return "child"

    async def retry_once(event: RunCancelled) -> None:
        if event.workflow_name == "replay.main" and not flow.calls:
            flow.calls.append("retried")
            await karu.workflow.retry(event.run_id)

    flow.client.app.events.listen(RunCancelled, retry_once)
    flow.define("replay.child", child)
    run_id = await flow.start(lambda ctx, payload: ctx.child("replay.child"))
    await flow.work()
    (child_run,) = await karu.workflow.list_runs(workflow_name="replay.child")
    await karu.workflow.cancel(child_run.id)
    await flow.work()
    assert flow.calls == ["retried"]
    await flow.work(later=3601)
    assert (await flow.status(run_id)).result == "child"


@pytest.mark.parametrize("operation", ["step", "sleep", "child"])
async def test_an_operation_inside_a_transaction_is_refused(flow: Harness, operation: str) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def work() -> None:
            async with db.current().transaction():
                if operation == "step":
                    await ctx.step("insert", flow.call("insert"))
                elif operation == "sleep":
                    await ctx.sleep(10)
                else:
                    await ctx.child("replay.child")

        await (ctx.step("outer", work) if operation == "step" else work())

    flow.define("replay.child", _child_failing(flow, times=0))
    run_id = await flow.start(body)
    await flow.work()
    assert "database transaction" in ((await flow.status(run_id)).error or "")
    assert flow.calls == []


async def test_a_step_may_open_a_transaction_in_a_test_transaction(tmp_path: Path) -> None:
    async with _harness(_sqlite(tmp_path), "database") as flow:

        async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            async def insert() -> str:
                async with db.current().transaction():
                    return "inserted"

            first = await ctx.step("insert", insert)
            return [first, *await ctx.parallel(insert, insert)]

        async with flow.client.refresh_database():
            run_id = await flow.start(body)
            await flow.manager.run_once(run_id)
            assert (await flow.status(run_id)).result == ["inserted"] * 3


async def test_the_error_of_a_task_group_names_what_failed(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(ctx.step("save", flow.call("save", OSError("disk full"))))

    run_id = await flow.start(body)
    await flow.work()
    error = (await flow.status(run_id)).error or ""
    assert "'save'" in error and "disk full" in error


@pytest.mark.parametrize("how", ["step", "parallel", "gather"])
async def test_retry_keeps_a_failure_that_a_flow_beside_the_failed_step_handled(
    flow: Harness, how: str
) -> None:
    ship_once = flow.call("ship", OSError("down"))

    async def ship() -> str:
        await _until(lambda: "invoice" in flow.calls)
        return ship_once()

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def pay() -> str:
            charge = flow.call("charge", OSError("declined"))
            try:
                if how == "parallel":
                    await ctx.parallel(charge, key="charge")
                elif how == "gather":
                    await asyncio.gather(ctx.step("charge", charge))
                return await ctx.step("charge", charge)
            except StepFailedError:
                return await ctx.step("invoice", flow.call("invoice"))

        return await asyncio.gather(pay(), ctx.step("ship", ship))

    run_id = await flow.start(body)
    await flow.work()
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["invoice", "ship"]
    assert flow.calls == ["charge", "invoice", "ship", "ship"]


async def test_a_task_left_by_an_inner_step_does_not_end_the_outer_one(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        left: list[asyncio.Task[Any]] = []

        async def leftover() -> None:
            await asyncio.sleep(0.01)
            await ctx.step("late", flow.call("late"))

        async def inner() -> None:
            left.append(asyncio.create_task(leftover()))

        async def outer() -> str:
            flow.calls.append("outer")
            await ctx.step("inner", inner)
            await asyncio.wait(left)
            assert left[0].exception() is not None
            return "done"

        return await ctx.step("outer", outer)

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == "done"
    assert flow.calls == ["outer"]


async def test_a_long_chain_of_errors_does_not_block_the_worker(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        def fail(depth: int) -> None:
            if depth == 0:
                raise OSError("deep")
            try:
                fail(depth - 1)
            except Exception as exc:
                raise RuntimeError(str(depth)) from exc

        fail(60)

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"


async def test_retry_finds_the_failure_that_a_group_was_raised_from(flow: Harness) -> None:
    charge = flow.call("charge", OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            return await ctx.step("charge", charge)
        except StepFailedError as exc:
            raise ExceptionGroup("many", [ValueError("wrapped")]) from exc

    run_id = await flow.start(body)
    await flow.work()
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == "charge"


async def test_an_error_that_is_its_own_cause_fails_the_step(flow: Harness) -> None:
    def fail() -> None:
        error = OSError("down")
        raise error from error

    run_id = await flow.start(lambda ctx, payload: ctx.step("fail", fail))
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"


async def test_a_steps_timeout_does_not_count_while_it_waits(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def slow() -> str:
            flow.calls.append("slow")
            await asyncio.sleep(0.3)
            return "slow"

        async def rest() -> str:
            if "slow" in flow.calls:
                await asyncio.sleep(0)
            await _until(lambda: "slow" in flow.calls)
            await ctx.sleep(60)
            return "rested"

        return await asyncio.gather(ctx.step("rest", rest, timeout=0.1), ctx.step("slow", slow))

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "waiting"
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == ["rested", "slow"]


async def test_a_step_left_behind_does_not_hold_up_the_result(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def slow() -> None:
            await _slow("b", flow)
            raise OSError("down")

        async def fail() -> None:
            await _until(lambda: "b" in flow.calls)
            raise OSError("down")

        try:
            await asyncio.gather(ctx.step("a", fail), ctx.step("b", slow, tries=3, backoff=60))
        except StepFailedError:
            return "handled"

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == "handled"
    assert flow.calls == ["b"]


async def test_one_retry_is_enough_for_children_that_failed_side_by_side(flow: Harness) -> None:
    down = [True]

    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        if down[0]:
            raise OSError("down")
        return "ok"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await asyncio.gather(
            *(ctx.child("replay.child", key=f"child {number}") for number in range(2))
        )

    flow.define("replay.child", child)
    run_id = await flow.start(body)
    for _ in range(3):
        await flow.work(later=1)
    run = await flow.status(run_id)
    if run.status == "waiting":  # only one of them is started next to a wait
        await flow.manager.recover(grace=timedelta(0))
        await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    down[0] = False
    await karu.workflow.retry(run_id)
    for _ in range(3):
        await flow.work(later=1)
    assert (await flow.status(run_id)).result == ["ok", "ok"]


async def test_the_sync_queue_runs_many_children_in_one_turn(tmp_path: Path) -> None:
    async with _harness(_sqlite(tmp_path), "memory", driver="sync") as flow:

        async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            flow.calls.append("turn")
            return [await ctx.child("replay.child", {"n": n}) for n in range(60)]

        flow.define("replay.child", _child_failing(flow, times=0))
        run_id = await flow.start(body)
        assert (await flow.status(run_id)).status == "completed"
        assert flow.calls.count("turn") == 1


async def test_one_retry_is_enough_after_the_end_of_the_turn_was_repeated(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    down = [True]
    together = asyncio.Barrier(2)

    async def work() -> str:
        if down[0]:
            await together.wait()
            raise OSError("down")
        return "ok"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await asyncio.gather(ctx.step("a", work), ctx.step("b", work))

    record, broken = flow.manager.store.record_event, [1]

    async def flaky(run_id: str, kind: str, *args: Any, **kwargs: Any) -> Any:
        if kind == "run_failed" and broken:
            broken.pop()
            raise ConnectionError("db blip")
        return await record(run_id, kind, *args, **kwargs)

    monkeypatch.setattr(flow.manager.store, "record_event", flaky)
    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=2)
    assert (await flow.status(run_id)).status == "failed"
    down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["ok", "ok"]


async def test_a_failure_does_not_leave_a_child_without_a_job(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    creating = asyncio.Event()
    create = flow.manager._create_child

    async def slow_create(*args: Any, **kwargs: Any) -> None:
        creating.set()
        await asyncio.sleep(0.1)
        await create(*args, **kwargs)

    monkeypatch.setattr(flow.manager, "_create_child", slow_create)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def fail() -> None:
            await creating.wait()
            raise OSError("down")

        return await asyncio.gather(ctx.step("a", fail), ctx.child("replay.child", key="kid"))

    flow.define("replay.child", _child_failing(flow, times=0))
    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    (child_run,) = await karu.workflow.list_runs(workflow_name="replay.child")
    assert child_run.status == "completed"


async def test_one_retry_runs_a_step_that_failed_while_the_turn_was_closing(
    flow: Harness,
) -> None:
    down = [True]

    async def slow() -> str:
        flow.calls.append("x")
        await asyncio.sleep(0.05)
        if down[0]:
            raise OSError("down")
        return "ok"

    async def broken() -> str:
        await _until(lambda: "x" in flow.calls)
        if down[0]:
            raise KeyError("a mistake in the workflow")
        return "fixed"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await asyncio.gather(broken(), ctx.step("x", slow))

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["fixed", "ok"]


async def test_a_mistake_after_a_handled_failure_does_not_undo_it(flow: Harness) -> None:
    broken = [True]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        with contextlib.suppress(StepFailedError):
            await ctx.step("x", flow.call("x", OSError("down")))
        if broken[0]:
            raise KeyError("a mistake in the workflow")
        return "handled"

    run_id = await flow.start(body)
    await flow.work()
    broken[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == "handled"
    assert flow.calls == ["x"]


async def test_a_try_that_times_out_while_a_failure_in_it_is_saved_undoes_that_failure(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    record, slow = flow.manager.store.record_event, [1]

    async def slow_record(run_id: str, kind: str, *args: Any, **kwargs: Any) -> Any:
        if kind == "step_failed" and slow:
            slow.pop()
            await asyncio.sleep(1.3)
        return await record(run_id, kind, *args, **kwargs)

    monkeypatch.setattr(flow.manager.store, "record_event", slow_record)
    work = flow.call("x", OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.step("outer", lambda: ctx.step("x", work), tries=2, timeout=1)

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == "x"
    assert flow.calls == ["x", "x"]


@pytest.mark.parametrize("wait_first", [False, True])
async def test_a_long_backoff_ends_on_time_next_to_a_longer_sleep(
    flow: Harness, wait_first: bool
) -> None:
    work = flow.call("x", OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        flows = [ctx.step("x", work, tries=2, backoff=10), ctx.sleep(86400, key="s")]
        await asyncio.gather(*(reversed(flows) if wait_first else flows))
        return "done"

    run_id = await flow.start(body)
    await flow.work()
    assert flow.calls == ["x"]
    await flow.work(later=11)
    assert flow.calls == ["x", "x"]
    assert (await flow.status(run_id)).status == "waiting"
    await flow.work(later=86400)
    assert (await flow.status(run_id)).result == "done"


async def test_a_wait_that_begins_during_a_short_backoff_wakes_up_for_it(flow: Harness) -> None:
    work = flow.call("x", OSError("down"))

    async def other(ctx: WorkflowContext) -> Any:
        await ctx.step("short", lambda: _slow("short", flow))
        return await ctx.wait_for_signal("go")

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await asyncio.gather(ctx.step("x", work, tries=2, backoff=2), other(ctx))

    run_id = await flow.start(body)
    await flow.work()
    assert flow.calls == ["x", "short"]
    await flow.work(later=3)
    assert flow.calls == ["x", "short", "x"]
    await karu.workflow.signal(run_id, "go", 1)
    await flow.work()
    assert (await flow.status(run_id)).result == ["x", 1]


async def test_repeating_the_end_of_a_turn_keeps_a_failure_handled_before_a_branch(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    handled = flow.call("h", OSError("down"))
    branch = flow.call("b", OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            await ctx.step("h", handled)
        except StepFailedError:
            return ["failed", *await ctx.parallel(branch)]
        return "worked"

    change, broken = flow.manager.store.transition_status, [1]

    async def flaky(run_id: str, status: str, *args: Any, **kwargs: Any) -> Any:
        if status == "failed" and broken:
            broken.pop()
            raise ConnectionError("db blip")
        return await change(run_id, status, *args, **kwargs)

    monkeypatch.setattr(flow.manager.store, "transition_status", flaky)
    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=2)
    assert (await flow.status(run_id)).status == "failed"
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["failed", "b"]
    assert flow.calls == ["h", "b", "b"]


async def test_retry_keeps_a_failure_handled_before_a_drain_in_a_branch(flow: Harness) -> None:
    handled = flow.call("x", OSError("down"))
    down = [True]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def cut_off() -> str:
            try:
                await ctx.step("x", handled)
            except StepFailedError:
                await ctx.inbox("m").drain()
                flow.calls.append("drained")
                if down[0]:
                    await asyncio.Event().wait()
                return "handled"
            return "worked"

        async def fail() -> str:
            if down[0]:
                await _until(lambda: "drained" in flow.calls)
                raise OSError("down")
            return "ok"

        return await ctx.parallel(cut_off, fail)

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["handled", "ok"]


async def test_one_retry_is_enough_for_a_parent_cancelled_while_it_waited(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.child("replay.child")

    flow.define("replay.child", _child_failing(flow, times=1))
    run_id = await flow.start(body)
    await flow.manager.run_once(run_id)
    await karu.workflow.cancel(run_id)
    await flow.work()  # the child fails
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).status == "completed"


async def test_a_backoff_that_ends_while_a_step_next_to_it_starts_does_not_block(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = flow.call("x", OSError("down"))
    renew = flow.manager.store.renew_lease

    async def slow_renew(*args: Any, **kwargs: Any) -> Any:
        if flow.calls == ["x", "before y"]:
            flow.calls.append("slow")
            await asyncio.sleep(0.1)
            flow.client.travel(timedelta(seconds=11))
        return await renew(*args, **kwargs)

    monkeypatch.setattr(flow.manager.store, "renew_lease", slow_renew)

    async def next_to_it(ctx: WorkflowContext) -> Any:
        await _until(lambda: "x" in flow.calls)
        flow.calls.append("before y")
        return await ctx.step("y", flow.call("y"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await asyncio.gather(ctx.step("x", work, tries=2, backoff=10), next_to_it(ctx))

    run_id = await flow.start(body)
    async with asyncio.timeout(5):
        await flow.work()
    await flow.work(later=11)
    assert (await flow.status(run_id)).result == ["x", "y"]


async def test_a_group_with_a_cancellation_fails_the_step(flow: Harness) -> None:
    async def work() -> None:
        flow.calls.append("x")
        raise BaseExceptionGroup("two failed", [asyncio.CancelledError(), OSError("down")])

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.step("x", work)

    run_id = await flow.start(body)
    await flow.work()
    run = await flow.status(run_id)
    assert run.status == "failed"
    assert "OSError: down" in (run.error or "")
    assert flow.calls == ["x"]


async def test_a_steps_timeout_also_limits_the_steps_that_a_failure_leaves_behind(
    flow: Harness,
) -> None:
    async def hangs() -> None:
        flow.calls.append("hangs")
        try:
            await asyncio.Event().wait()
        finally:
            flow.calls.append("stopped")

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def both() -> Any:
            return await asyncio.gather(
                ctx.step("hangs", hangs), ctx.step("fails", flow.call("f", OSError("down")))
            )

        return await ctx.step("outer", both, timeout=0.2)

    run_id = await flow.start(body)
    async with asyncio.timeout(5):
        await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    assert flow.calls == ["hangs", "f", "stopped"]


async def test_one_retry_runs_a_step_that_failed_after_the_run_was_cancelled(
    flow: Harness,
) -> None:
    down = [True]

    async def slow() -> str:
        flow.calls.append("a")
        if down[0]:
            await _until(lambda: "over" in flow.calls)
            await asyncio.sleep(0.05)
            raise OSError("down")
        return "ok"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def other() -> Any:
            await ctx.step("b", cancel)
            flow.calls.append("over")
            return await ctx.step("c", flow.call("c"))

        async def cancel() -> None:
            await _until(lambda: "a" in flow.calls)
            await karu.workflow.cancel(ctx.run_id)

        return await asyncio.gather(ctx.step("a", slow), other())

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "cancelled"
    down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["ok", "c"]


async def test_a_timeout_during_a_save_undoes_failures_at_every_depth(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    record, slow = flow.manager.store.record_event, [1]

    async def slow_record(run_id: str, kind: str, key: str, *args: Any, **kwargs: Any) -> Any:
        if kind == "step_failed" and "mid #" in key and slow:
            slow.pop()
            await asyncio.sleep(1.3)
        return await record(run_id, kind, key, *args, **kwargs)

    monkeypatch.setattr(flow.manager.store, "record_event", slow_record)
    work = flow.call("x", OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def mid() -> Any:
            return await ctx.step("x", work)

        return await ctx.step("outer", lambda: ctx.step("mid", mid), tries=2, timeout=1)

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == "x"
    assert flow.calls == ["x", "x"]


async def test_a_child_wakes_its_parent_during_a_long_backoff_next_to_it(flow: Harness) -> None:
    async def next_to_it(ctx: WorkflowContext) -> Any:
        result = await ctx.child("replay.child", key="c")
        flow.calls.append("after")
        return result

    work = flow.call("x", OSError("down"))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await asyncio.gather(next_to_it(ctx), ctx.step("x", work, tries=2, backoff=3600))

    flow.define("replay.child", _child_failing(flow, times=0))
    run_id = await flow.start(body)
    await flow.work()
    assert "after" in flow.calls
    await flow.work(later=3601)
    assert (await flow.status(run_id)).result == ["child", "x"]


async def test_a_lock_shared_by_branches_does_not_block_a_cancelled_run(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flow.manager, "_lease_seconds", 0.3)
    lock = asyncio.Lock()

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def one(n: int) -> Any:
            flow.calls.append(f"branch {n}")
            async with lock:
                await _until(lambda: "branch 1" in flow.calls)
                await karu.workflow.cancel(ctx.run_id)
                return await ctx.step("inner", flow.call("inner"))

        return await ctx.parallel(lambda: one(0), lambda: one(1))

    run_id = await flow.start(body)
    async with asyncio.timeout(5):
        await flow.work()
    assert (await flow.status(run_id)).status == "cancelled"
    assert "inner" not in flow.calls


async def test_awaiting_a_task_that_a_finished_step_left_fails_the_run(flow: Harness) -> None:
    over = asyncio.Event()

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        left: list[asyncio.Task[Any]] = []

        async def background() -> Any:
            await over.wait()
            return await ctx.step("late", flow.call("late"))

        async def work() -> None:
            left.append(asyncio.create_task(background()))

        await ctx.step("a", work)
        over.set()
        return await left[0]

    run_id = await flow.start(body)
    await flow.work()
    run = await flow.status(run_id)
    assert run.status == "failed"
    assert "goes on after" in (run.error or "")
    assert flow.calls == []


async def test_a_lease_that_cannot_be_released_does_not_lose_the_event(
    flow: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    renew = flow.manager.store.renew_lease
    released: list[str] = []

    async def flaky(run_id: str, *args: Any, **kwargs: Any) -> Any:
        if (await flow.status(run_id)).status == "cancelled":
            released.append(run_id)
            raise ConnectionError("db blip")
        return await renew(run_id, *args, **kwargs)

    ended: list[str] = []
    flow.client.app.events.listen(RunCancelled, lambda event: ended.append(event.workflow_name))

    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.wait_for_signal("never")

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.child("replay.child")

    flow.define("replay.child", child)
    run_id = await flow.start(body)
    await flow.work()
    (child_run,) = await karu.workflow.list_runs(workflow_name="replay.child")
    monkeypatch.setattr(flow.manager.store, "renew_lease", flaky)
    await karu.workflow.cancel(child_run.id)
    await flow.work()
    assert (await flow.status(run_id)).status == "cancelled"
    assert run_id in released
    assert ended == ["replay.child", "replay.main"]


async def test_a_result_that_the_store_refuses_fails_the_run(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = flow.manager.store.transition_status

    async def picky(run_id: str, status: str, *args: Any, **kwargs: Any) -> Any:
        if status == "completed":
            raise ValueError("too large")
        return await change(run_id, status, *args, **kwargs)

    monkeypatch.setattr(flow.manager.store, "transition_status", picky)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        flow.calls.append("turn")
        return "large"

    run_id = await flow.start(body)
    await flow.work()
    run = await flow.status(run_id)
    assert run.status == "failed"
    assert "too large" in (run.error or "")
    assert flow.calls == ["turn"]


@pytest.mark.parametrize("ending", ["completed", "cancelled"])
async def test_an_end_that_was_saved_without_a_reply_is_announced(
    flow: Harness, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    change, broken = flow.manager.store.transition_status, [1]

    async def no_reply(run_id: str, status: str, *args: Any, **kwargs: Any) -> Any:
        saved = await change(run_id, status, *args, **kwargs)
        if status == ending and broken:
            broken.pop()
            raise ConnectionError("lost the connection")
        return saved

    monkeypatch.setattr(flow.manager.store, "transition_status", no_reply)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.child("replay.child")

    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        if ending == "cancelled":
            raise WorkflowCancelledError("no longer needed")

    flow.define("replay.child", child)
    run_id = await flow.start(body)
    await flow.work()
    assert not broken
    assert (await flow.status(run_id)).status == ending


async def test_durations_up_to_a_fixed_time_are_checked_only_once(flow: Harness) -> None:
    ends = karu.dates.now() + timedelta(seconds=30)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        left = ends - karu.dates.now()
        await ctx.step("a", lambda: _slow("a", flow), timeout=left)
        await ctx.claim_token("go", ttl=left)
        await ctx.sleep(60)
        return "done"

    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == "done"


async def test_a_queue_that_is_down_does_not_lose_a_start_or_signal(
    flow: Harness, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.wait_for_signal("go")

    run_id = await flow.start(body)
    await flow.work()

    async def down(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("queue down")

    with monkeypatch.context() as patch:
        patch.setattr(flow.manager, "_enqueue", down)
        async with db.transaction():
            await karu.workflow.start("replay.main", run_id="later")
            await karu.workflow.signal(run_id, "go", 1)
    assert "Could not queue workflow run later" in caplog.text
    assert "Could not wake workflow run" in caplog.text
    flow.client.travel(timedelta(minutes=5))
    assert await flow.manager.recover() == 2
    await flow.work()
    assert (await flow.status(run_id)).result == 1
    assert (await flow.status("later")).status == "waiting"


async def test_cancelling_a_child_again_wakes_its_parent(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.wait_for_signal("never")

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.child("replay.child")

    async def down(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("queue down")

    flow.define("replay.child", child)
    run_id = await flow.start(body)
    await flow.work()
    (child_run,) = await karu.workflow.list_runs(workflow_name="replay.child")
    with monkeypatch.context() as patch:
        patch.setattr(flow.manager, "_enqueue", down)
        with pytest.raises(ConnectionError):
            await karu.workflow.cancel(child_run.id)
    await karu.workflow.cancel(child_run.id)
    await flow.work()
    assert (await flow.status(run_id)).status == "cancelled"


async def test_a_refused_event_does_not_put_the_payload_in_the_error(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = flow.manager.store.record_event

    async def picky(run_id: str, kind: str, key: str, payload: Any, **kwargs: Any) -> Any:
        if kind == "step":
            cause = ValueError("refused\nDETAIL: SECRET")
            raise DBAPIError("INSERT INTO workflow_history", {"payload": payload}, cause)
        return await record(run_id, kind, key, payload, **kwargs)

    monkeypatch.setattr(flow.manager.store, "record_event", picky)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.step("a", lambda: "SECRET")

    run_id = await flow.start(body)
    await flow.work()
    error = (await flow.status(run_id)).error or ""
    assert "ValueError: refused" in error
    assert "SECRET" not in error


class _Booking(BaseModel):
    model_config = ConfigDict(strict=True)

    day: date


async def test_an_inbox_reads_dates_with_a_strict_schema(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return (await ctx.inbox("booking", _Booking).receive()).day.year

    run_id = await flow.start(body)
    await karu.workflow.signal(run_id, "booking", {"day": "2026-01-01"})
    await flow.work()
    assert (await flow.status(run_id)).result == 2026


async def test_ids_and_queues_that_do_not_fit_are_refused(flow: Harness) -> None:
    with pytest.raises(ValueError, match="run id is longer than 64"):
        await karu.workflow.start("replay.main", run_id="x" * 65)
    flow.define("replay.main", _child_failing(flow, times=0))
    with pytest.raises(ValueError, match="queue name is longer than 128"):
        await karu.workflow.start("replay.main", queue="x" * 192)


async def test_a_step_that_hangs_fails_after_the_default_timeout(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[float | None] = []

    async def give_up(awaitable: Any, timeout: float | None) -> Any:
        waited.append(timeout)
        awaitable.close()
        raise TimeoutError

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.step("a", lambda: _slow("a", flow))

    run_id = await flow.start(body)
    monkeypatch.setattr("karu.workflow.engine.asyncio.wait_for", give_up)
    await flow.manager.run_once(run_id)
    assert waited == [3600]
    assert (await flow.status(run_id)).status == "failed"


async def test_a_stopping_worker_does_not_run_cleanup_steps(flow: Harness) -> None:
    going = [True]

    async def work() -> str:
        flow.calls.append("work")
        if going[0]:
            await asyncio.Event().wait()
        return "worked"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            return await ctx.step("work", work)
        finally:
            await ctx.step("release", flow.call("release"))

    run_id = await flow.start(body)
    turn = asyncio.create_task(flow.manager.run_once(run_id))
    await _until(lambda: "work" in flow.calls)
    turn.cancel()
    await asyncio.wait([turn], timeout=5)
    assert turn.cancelled()
    going[0] = False
    await flow.work()
    assert (await flow.status(run_id)).result == "worked"
    assert flow.calls == ["work", "work", "release"]


async def test_a_step_that_hides_its_cancellation_is_not_a_failed_try(flow: Harness) -> None:
    going = [True]

    async def work() -> str:
        flow.calls.append("work")
        try:
            if going[0]:
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise RuntimeError("aborted") from None
        return "worked"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.step("work", work)

    run_id = await flow.start(body)
    turn = asyncio.create_task(flow.manager.run_once(run_id))
    await _until(lambda: "work" in flow.calls)
    turn.cancel()
    await asyncio.wait([turn], timeout=5)
    assert (await flow.status(run_id)).status == "pending"
    going[0] = False
    await flow.work()
    assert (await flow.status(run_id)).result == "worked"


async def test_a_try_after_the_time_is_up_times_out(flow: Harness) -> None:
    ends = karu.dates.now() + timedelta(seconds=20)
    work = flow.call("a", OSError("down"))

    async def fn() -> str:
        return work()

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            return await ctx.step("a", fn, tries=2, backoff=30, timeout=ends - karu.dates.now())
        except StepFailedError as exc:
            return exc.error

    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=31)
    assert "TimeoutError" in (await flow.status(run_id)).result
    assert flow.calls == ["a"]


async def test_a_new_child_that_fails_after_a_retry_is_not_retried_too(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.step("first", first)
        return await ctx.child("replay.child")

    first = flow.call("first", OSError("down"))
    flow.define("replay.child", _child_failing(flow, times=1))
    flow.client.freeze_time()
    run_id = await flow.start(body)
    await flow.work()
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    assert flow.calls == ["first", "first", "child"]


async def test_a_workflow_can_handle_a_bad_queue_name_for_a_child(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            return await ctx.child("replay.child", queue="q" * 200)
        except ValueError:
            return "handled"

    flow.define("replay.child", _child_failing(flow, times=0))
    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == "handled"


async def test_a_queue_that_is_down_while_a_wait_is_saved_does_not_delay_the_run(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    child_ids: list[str] = []
    change = flow.manager.store.transition_status

    async def child_ends_first(run_id: str, status: str, *args: Any, **kwargs: Any) -> Any:
        if status == "waiting" and run_id not in child_ids and not child_ids:
            (child_run,) = await karu.workflow.list_runs(workflow_name="replay.child")
            child_ids.append(child_run.id)
            await flow.manager.run_once(child_run.id)
        return await change(run_id, status, *args, **kwargs)

    enqueue, broken = flow.manager._enqueue, [1]

    async def flaky(run_id: str, **kwargs: Any) -> None:
        if kwargs.get("child_ended") and broken:
            broken.pop()
            raise ConnectionError("queue down")
        await enqueue(run_id, **kwargs)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def kid() -> None:
            await ctx.child("replay.child", key="c")
            flow.calls.append("parent heard")

        work = flow.call("b", OSError("down"))
        await asyncio.gather(kid(), ctx.step("b", work, tries=2, backoff=3600))

    monkeypatch.setattr(flow.manager.store, "transition_status", child_ends_first)
    monkeypatch.setattr(flow.manager, "_enqueue", flaky)
    flow.define("replay.child", _child_failing(flow, times=0))
    await flow.start(body)
    await flow.work()
    await flow.work(later=2)
    assert not broken
    assert "parent heard" in flow.calls


async def test_a_cancel_in_a_transaction_is_announced_while_the_queue_is_down(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.wait_for_signal("never")

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.child("replay.child")

    async def down(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("queue down")

    ended: list[str] = []
    flow.client.app.events.listen(RunCancelled, lambda event: ended.append(event.workflow_name))
    flow.define("replay.child", child)
    await flow.start(body)
    await flow.work()
    (child_run,) = await karu.workflow.list_runs(workflow_name="replay.child")
    monkeypatch.setattr(flow.manager, "_enqueue", down)
    with pytest.raises(ConnectionError):
        async with db.transaction():
            await karu.workflow.cancel(child_run.id)
    assert ended == ["replay.child"]


@pytest.mark.parametrize("nested", [False, True])
async def test_collecting_the_exceptions_of_a_wait_still_waits(flow: Harness, nested: bool) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def both() -> Any:
            return await asyncio.gather(
                ctx.step("a", flow.call("a")), ctx.sleep(60), return_exceptions=True
            )

        return await (ctx.step("outer", both) if nested else both())

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "waiting"
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == ["a", None]


@pytest.mark.parametrize("wait_first", [False, True])
async def test_the_handler_of_a_failure_does_not_wait_for_a_sleep_next_to_it(
    flow: Harness, wait_first: bool
) -> None:
    charge = [flow.call("charge 0", OSError("down")), flow.call("charge 1", OSError("down"))]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def handles() -> None:
            for n in range(2):
                with contextlib.suppress(StepFailedError):
                    await ctx.step(f"charge {n}", charge[n])
            await ctx.step("invoice", flow.call("invoice"))

        flows = [handles(), ctx.sleep(timedelta(days=3))]
        await asyncio.gather(*(reversed(flows) if wait_first else flows))

    await flow.start(body)
    await flow.work()
    assert flow.calls == ["charge 0", "charge 1", "invoice"]


async def test_cancel_frees_a_worker_from_code_that_hangs_outside_a_step(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flow.manager, "_lease_seconds", 0.3)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        flow.calls.append("hangs")
        await asyncio.Event().wait()

    run_id = await flow.start(body)
    working = asyncio.create_task(flow.work())
    await _until(lambda: "hangs" in flow.calls)
    await karu.workflow.cancel(run_id)
    async with asyncio.timeout(5):
        await working
    await karu.workflow.retry(run_id)


async def test_code_that_hangs_outside_a_step_fails_the_run(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flow.manager, "_lease_seconds", 0.3)
    monkeypatch.setattr("karu.workflow.turn.STEP_TIMEOUT", timedelta(seconds=0.2))

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await asyncio.Event().wait()

    run_id = await flow.start(body)
    async with asyncio.timeout(5):
        await flow.work()
    assert "outside its steps" in ((await flow.status(run_id)).error or "")


async def test_steps_nested_too_deep_are_refused(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def nest(level: int) -> Any:
            return await ctx.step(f"{level} " + "x" * 60, lambda: nest(level + 1))

        return await nest(0)

    run_id = await flow.start(body)
    await flow.work()
    assert "nested too deep" in ((await flow.status(run_id)).error or "")


async def test_a_workflow_class_with_a_bad_queue_is_refused(flow: Harness) -> None:
    class BadQueue(Workflow):
        name = "replay.bad_queue"
        queue = "q" * 129

    with pytest.raises(ValueError, match="queue name is longer"):
        flow.manager.register(BadQueue)


async def test_a_waiting_parent_queues_each_child_only_once(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        kids = [ctx.child("replay.child", key=f"c{n}", queue="kids") for n in range(5)]
        return await asyncio.gather(*kids)

    flow.define("replay.child", _child_failing(flow, times=0))
    run_id = await flow.start(body)
    await flow.work()
    for _ in range(3):
        await flow.manager.run_once(run_id)
    assert await flow.queue.size("kids") == 5
    await Worker(
        flow.client.app.queue, queues=("kids", "default"), stop_when_empty=True, log_jobs=False
    ).run()
    assert (await flow.status(run_id)).result == ["child"] * 5


async def test_a_handled_task_group_does_not_change_how_a_later_step_fails(flow: Harness) -> None:
    async def awaits_cancelled() -> None:
        flow.calls.append("b")
        task = asyncio.create_task(asyncio.sleep(60))
        task.cancel()
        await task

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(ctx.step("a", flow.call("a", OSError("down"))))
        except* StepFailedError:
            pass
        try:
            return await ctx.step("b", awaits_cancelled, tries=3)
        except StepFailedError:
            return "handled"

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == "handled"
    assert flow.calls == ["a", "b", "b", "b"]


async def test_a_workflow_can_use_the_queue_named_default(flow: Harness) -> None:
    class OnDefault(Workflow):
        name = "replay.on_default"
        queue = "default"

    class Unset(Workflow):
        name = "replay.unset"

    manager = WorkflowManager(workflows=[OnDefault, Unset], default_queue="other")
    assert manager._queue_for("replay.on_default") == "default"
    assert manager._queue_for("replay.unset") == "other"


async def test_a_cancelled_turn_stops_the_steps_left_behind(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def slow() -> None:
            flow.calls.append("slow")
            try:
                await asyncio.Event().wait()
            finally:
                flow.calls.append("stopped")

        async def fail() -> None:
            await _until(lambda: "slow" in flow.calls)
            flow.calls.append("failed")
            raise OSError("down")

        return await asyncio.gather(ctx.step("a", fail), ctx.step("slow", slow))

    run_id = await flow.start(body)
    turn = asyncio.create_task(flow.manager.run_once(run_id))
    await _until(lambda: "failed" in flow.calls)
    await asyncio.sleep(0.1)
    turn.cancel()
    await asyncio.wait([turn])
    assert (await flow.status(run_id)).status == "pending"
    assert flow.calls == ["slow", "failed", "stopped"]


# --- A store or queue that is down ---


async def _charge_and_ship(flow: Harness, ctx: WorkflowContext) -> Any:
    try:
        await ctx.step("charge", flow.call("charge"))
        return await ctx.step("ship", flow.call("ship"))
    except Exception:
        return await ctx.step("refund", flow.call("refund"))


def _fail(monkeypatch: pytest.MonkeyPatch, target: Any, method: str, broken: list[int]) -> None:
    """Make ``target.method`` raise until ``broken[0]`` has counted down to zero."""
    original = getattr(target, method)

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        if broken[0] and (method != "record_event" or {"ship", "store_probe"} & set(args[:3])):
            broken[0] -= 1
            raise ConnectionError("down")
        return await original(*args, **kwargs)

    monkeypatch.setattr(target, method, flaky)


async def test_a_short_store_error_does_not_repeat_the_step(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail(monkeypatch, flow.manager.store, "record_event", [2])
    run_id = await flow.start(lambda ctx, payload: _charge_and_ship(flow, ctx))
    await flow.work()
    assert (await flow.status(run_id)).result == "ship"
    assert flow.calls == ["charge", "ship"]


async def test_a_store_that_saves_nothing_repeats_the_turn_later(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = [0]

    async def ship() -> str:
        flow.calls.append("ship")
        if flow.calls.count("ship") == 1:
            broken[0] = 3  # two tries, then the check whether it saves anything else
        return "ship"

    _fail(monkeypatch, flow.manager.store, "record_event", broken)
    run_id = await flow.start(lambda ctx, payload: ctx.step("ship", ship))
    await flow.work()
    assert (await flow.status(run_id)).status == "pending"
    await flow.work(later=2)
    assert (await flow.status(run_id)).result == "ship"
    assert flow.calls == ["ship", "ship"]


async def test_a_store_that_refuses_an_event_fails_the_run(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = flow.manager.store.record_event

    async def refuse_ship(run_id: str, kind: str, key: str, *args: Any, **kwargs: Any) -> Any:
        if key == "ship":
            raise ConnectionError("down")
        return await record(run_id, kind, key, *args, **kwargs)

    monkeypatch.setattr(flow.manager.store, "record_event", refuse_ship)
    run_id = await flow.start(lambda ctx, payload: _charge_and_ship(flow, ctx))
    await flow.work()
    run = await flow.status(run_id)
    assert run.status == "failed"
    assert "ConnectionError: down" in (run.error or "")
    assert flow.calls == ["charge", "ship"]


@pytest.mark.parametrize("during", ["start", "retry"])
async def test_a_queue_that_is_down_does_not_lose_a_child(
    flow: Harness, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    broken = [0]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.child("replay.child")

    flow.define("replay.child", _child_failing(flow, times=int(during == "retry")))
    run_id = await flow.start(body)
    if during == "retry":
        await flow.work()
        assert (await flow.status(run_id)).status == "failed"
        await karu.workflow.retry(run_id)
    _fail(monkeypatch, flow.manager, "_enqueue", broken)
    broken[0] = 1
    await flow.work()
    assert (await flow.status(run_id)).status == "pending"
    await flow.work(later=2)
    assert (await flow.status(run_id)).result == "child"


async def test_a_timer_the_queue_cannot_delay_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.sleep(60)
        return "rested"

    async with _harness(_sqlite(tmp_path), "database", driver="sync") as flow:
        with caplog.at_level(logging.WARNING, logger="karu.workflow"):
            run_id = await flow.start(body)
        assert "can't delay jobs" in caplog.text
        flow.client.travel(timedelta(minutes=5))
        assert await flow.manager.recover() == 1
        assert (await flow.status(run_id)).result == "rested"


# --- What is stored ---


async def test_changing_the_payload_does_not_change_the_saved_one(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        first = payload["items"].pop(0)
        await ctx.sleep(60)
        return first

    run_id = await flow.start(body, {"items": [1, 2, 3]})
    await flow.work()
    await flow.work(later=61)
    assert (await flow.status(run_id)).result == 1


async def test_inspect_hides_links_and_tokens(flow: Harness) -> None:
    tokens: list[str] = []

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        tokens.append(await ctx.claim_token("go"))
        return "ok"

    run_id = await flow.start(body)
    await flow.work()
    result = await flow.client.command().run("workflow:inspect", run_id)
    assert result.exit_code == 0
    assert "<hidden>" in result.output
    assert tokens[0][:20] not in result.output


async def _check_awkward_text(flow: Harness) -> None:
    async def fails(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        flow.calls.append("run")
        raise ValueError("bad input 'a\x00b\ud800'")

    async def long_names(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        prefix = "sync:" + "a" * 260
        steps = [await ctx.step(prefix + end, flow.call(end)) for end in ("x", "y")]
        return [*steps, await ctx.wait_for_signal("s" * 250)]

    async def bad_name(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await ctx.step("a\x00b", flow.call("never"))

    failing = await flow.start(fails)
    flow.define("replay.long", long_names)
    flow.define("replay.bad", bad_name)
    long = await karu.workflow.start("replay.long")
    bad = await karu.workflow.start("replay.bad")
    await flow.work()
    assert (await flow.status(failing)).status == "failed"
    assert "can't be stored" in ((await flow.status(bad)).error or "")
    await karu.workflow.signal(long, "s" * 250, "go")
    await flow.work()
    assert (await flow.status(long)).result == ["x", "y", "go"]
    assert flow.calls == ["run", "x", "y"]
    with pytest.raises(ValueError, match="longer than 255"):
        await karu.workflow.signal(long, "s" * 256)


async def test_awkward_text_is_stored(flow: Harness) -> None:
    await _check_awkward_text(flow)


async def test_awkward_text_is_stored_postgres(pg_schema_url: str) -> None:
    async with _harness(pg_schema_url, "database") as flow:
        await _check_awkward_text(flow)


async def test_a_signal_sent_in_a_transaction_wakes_a_run_that_is_about_to_wait_postgres(
    pg_schema_url: str,
) -> None:
    turn_saved = asyncio.Event()
    signaled = asyncio.Event()

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        # Outside a step: the turn is running while the transaction below is open.
        signaling.set()
        await signaled.wait()
        return await ctx.wait_for_signal("approved")

    async with _harness(pg_schema_url, "database") as flow:
        signaling = asyncio.Event()
        run_id = await flow.start(body)

        async def _approve() -> None:
            await signaling.wait()
            async with flow.client.app.db.transaction():
                await karu.workflow.signal(run_id, "approved", "yes")
                signaled.set()
                await turn_saved.wait()

        approving = asyncio.create_task(_approve())
        await flow.manager.run_once(run_id)
        assert (await flow.status(run_id)).status == "waiting"
        await flow.queue.clear()
        turn_saved.set()
        await approving
        await flow.work()
        assert (await flow.status(run_id)).result == "yes"


async def test_fake_workflows_accept_what_the_app_does_not_register(tmp_path: Path) -> None:
    class Kid(Workflow):
        name = "replay.kid"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return "kid"

    class Parent(Workflow):
        name = "replay.parent"

        async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
            return await ctx.child(Kid)

    async with _harness(_sqlite(tmp_path), "memory") as flow:
        with flow.client.fake_workflows() as fake:
            await karu.workflow.start("billing.invoice", {"id": 1})
            with fake:  # entering it twice still puts the real one back
                fake.assert_started("billing.invoice")
            run_id = await karu.workflow.start(Parent)
            await fake.manager.run_once(run_id)
            fake.assert_started(Kid)
            assert (await karu.workflow.status(run_id)).status == "waiting"
        assert flow.client.app.workflows is not fake.manager


async def test_fake_workflows_resume_a_run_they_did_not_start(tmp_path: Path) -> None:
    async with _harness(_sqlite(tmp_path), "memory") as flow:
        keys = flow.manager._claim_sign_keys()
        token = sign_claim_token("run-x", "go", karu.dates.now() + timedelta(hours=1), keys)
        with flow.client.fake_workflows() as fake:
            await karu.workflow.resume_with_token(token, 1)
            fake.assert_signaled("run-x", "go")


# --- Groups of parallel branches side by side ---


def _side_by_side(flow: Harness, keys: dict[str, str | None], *, listen: bool = True) -> Body:
    """Flows "a" and "b" that each load and then charge; "a" loads slower, but replays first."""

    asked: set[str] = set()

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def one(name: str) -> list[Any]:
            async def load() -> None:
                if name == "a":
                    # Without a key, "b" is refused and never charges.
                    await _until(
                        lambda: "charge-b" in flow.calls or (keys["b"] is None and "b" in asked)
                    )

            await ctx.step(f"load-{name}", load)
            asked.add(name)
            return [name, await ctx.parallel(flow.call(f"charge-{name}"), key=keys[name])]

        results = await asyncio.gather(one("a"), one("b"), return_exceptions=not listen)
        await ctx.sleep(30)
        return results

    return body


async def _save_as_before(flow: Harness, run_id: str, *names: str) -> None:
    """Save branches as a version of Karu without ``key=`` did."""
    for name in names:
        await flow.manager.store.record_event(run_id, "step", name.partition("=")[0], name[-8:])


@pytest.mark.parametrize("listen", [True, False])
async def test_groups_side_by_side_without_a_key_are_refused(flow: Harness, listen: bool) -> None:
    run_id = await flow.start(_side_by_side(flow, {"a": None, "b": None}, listen=listen))
    await flow.work()
    await flow.work(later=31)
    run = await flow.status(run_id)
    assert run.status == "failed"
    assert "key=" in (run.error or "")
    assert "charge-a" not in flow.calls


async def test_groups_side_by_side_keep_their_own_results_by_key(flow: Harness) -> None:
    run_id = await flow.start(_side_by_side(flow, {"a": "a", "b": "b"}))
    await flow.work()
    await flow.work(later=31)
    assert (await flow.status(run_id)).result == [["a", ["charge-a"]], ["b", ["charge-b"]]]
    assert sorted(flow.calls) == ["charge-a", "charge-b"]


async def test_swapped_groups_of_an_older_run_are_refused_and_go_on_by_key(flow: Harness) -> None:
    saved = ("load-a=xxxxxxxx", "load-b=xxxxxxxx")
    keys: dict[str, str | None] = {"a": None, "b": None}
    run_id = await flow.start(_side_by_side(flow, keys))
    await _save_as_before(
        flow, run_id, *saved, "parallel:1:branch_0=charge-b", "parallel:2:branch_0=charge-a"
    )
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"

    keys.update(a="2", b="1")
    await karu.workflow.retry(run_id)
    await flow.work()
    await flow.work(later=31)
    assert (await flow.status(run_id)).result == [["a", ["charge-a"]], ["b", ["charge-b"]]]
    assert flow.calls == []


async def test_groups_that_the_workflow_or_step_makes_itself_need_no_key(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def group(name: str, key: str | None = None) -> list[Any]:
            return await ctx.parallel(flow.call(name), key=key)

        async def nested() -> list[Any]:
            return [*await group("a"), *await group("b")]

        results = [await group("1")]
        # A step has a task of its own, wherever it is called.
        results += await asyncio.gather(group("side", "side"), ctx.step("nested", nested))
        results += [await group("2"), await asyncio.wait_for(group("3"), 5)]
        await ctx.sleep(30)
        return results

    run_id = await flow.start(body)
    await flow.work()
    await flow.work(later=31)
    assert (await flow.status(run_id)).result == [["1"], ["side"], ["a", "b"], ["2"], ["3"]]
    assert sorted(flow.calls) == ["1", "2", "3", "a", "b", "side"]
    keys = [event.key for event in await karu.workflow.history(run_id)]
    assert [f"parallel:{n}:branch_0" in keys for n in range(1, 5)] == [True, True, True, False]


@pytest.mark.parametrize("how", ["gather", "create_task", "task_group"])
async def test_a_single_group_in_another_task_needs_a_key(flow: Harness, how: str) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        group = ctx.parallel(flow.call("side"))
        if how == "gather":
            await asyncio.gather(group)
        elif how == "create_task":
            await asyncio.create_task(group)
        else:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(group)

    run_id = await flow.start(body)
    await flow.work()
    run = await flow.status(run_id)
    assert run.status == "failed"
    assert "without a key=" in (run.error or "")
    assert flow.calls == []


async def test_keyed_groups_run_next_to_steps_in_a_loop(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        results: list[Any] = []
        for n in range(3):
            results += await asyncio.gather(
                ctx.parallel(flow.call(f"group-{n}"), key=f"group-{n}"),
                ctx.step(f"step-{n}", flow.call(f"step-{n}")),
            )
            await ctx.sleep(30)
        return results

    run_id = await flow.start(body)
    await flow.work()
    for _ in range(3):
        await flow.work(later=31)
    expected = [each for n in range(3) for each in ([f"group-{n}"], f"step-{n}")]
    assert (await flow.status(run_id)).result == expected
    assert len(flow.calls) == 6


@pytest.mark.parametrize("catch", ["except", "gather"])
@pytest.mark.parametrize("in_step", [False, True])
async def test_nothing_starts_after_a_refused_group(
    flow: Harness, catch: str, in_step: bool
) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        started = asyncio.Event()

        async def busy() -> str:
            started.set()
            await asyncio.sleep(0.05)
            return flow.call("busy")()

        async def go_on(name: str) -> None:
            with contextlib.suppress(BaseException):
                await ctx.step(name, flow.call(name))
            with contextlib.suppress(BaseException):
                await ctx.parallel(flow.call(name), key=name)

        async def side() -> None:
            await started.wait()
            if catch == "gather":
                await ctx.parallel(flow.call("side"))
                return
            with contextlib.suppress(BaseException):
                await ctx.parallel(flow.call("side"))
            await go_on("side-after")

        async def flows() -> str:
            await asyncio.gather(side(), ctx.step("busy", busy), return_exceptions=True)
            await go_on("after")
            return "done"

        return await (ctx.step("outer", flows) if in_step else flows())

    run_id = await flow.start(body)
    await flow.work()
    run = await flow.status(run_id)
    assert (run.status, run.result) == ("failed", None)
    assert "without a key=" in (run.error or "")
    assert flow.calls == ["busy"]  # it was at work already
    saved = [ev.key for ev in await karu.workflow.history(run_id) if ev.kind == "step"]
    assert saved == ["outer > busy" if in_step else "busy"]


@pytest.mark.parametrize("after", ["at once", "later"])
async def test_a_group_after_the_workflow_has_ended_leaves_the_run_alone(
    flow: Harness, after: str
) -> None:
    going = asyncio.Event()
    left: list[asyncio.Task[Any]] = []

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def leftover() -> None:
            await going.wait()
            await ctx.parallel(flow.call("leftover"))

        left.append(asyncio.create_task(leftover()))
        await asyncio.sleep(0)
        if after == "at once":
            going.set()
        return "done"

    run_id = await flow.start(body)
    await flow.work()
    going.set()
    (error,) = await asyncio.gather(*left, return_exceptions=True)
    assert "goes on after the workflow or step" in str(error)
    run = await flow.status(run_id)
    assert (run.status, run.result, run.error) == ("completed", "done", None)
    assert flow.calls == []


async def test_a_group_after_its_step_has_ended_leaves_the_run_alone(flow: Harness) -> None:
    left: list[asyncio.Task[Any]] = []

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        going = asyncio.Event()

        async def leaving() -> None:
            async def leftover() -> None:
                await going.wait()
                await ctx.parallel(flow.call("leftover"))

            left.append(asyncio.create_task(leftover()))
            raise OSError("down")

        try:
            await ctx.step("leaving", leaving)
        except StepFailedError:
            going.set()
            await asyncio.wait(left)
            return await ctx.step("handled", flow.call("handled"))

    run_id = await flow.start(body)
    await flow.work()
    assert "goes on after the workflow or step" in str(left[0].exception())
    run = await flow.status(run_id)
    assert (run.status, run.result) == ("completed", "handled")
    assert flow.calls == ["handled"]


@pytest.mark.parametrize(
    ("how", "first"),
    [
        ("gather", "refusal"),
        ("gather", "failure"),
        ("task_group", "refusal"),
        ("task_group", "failure"),
        ("await_later", "refusal"),
    ],
)
@pytest.mark.parametrize("in_step", [False, True])
async def test_one_retry_is_enough_when_a_step_fails_next_to_a_refused_group(
    flow: Harness, how: str, in_step: bool, first: str
) -> None:
    keys: list[str | None] = [None]
    pay_once = flow.call("pay", OSError("down"))
    paying = asyncio.Event()

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def pay() -> str:
            paying.set()
            if first == "refusal":
                await asyncio.sleep(0.05)
            return pay_once()

        async def side() -> list[Any]:
            await paying.wait()
            if first == "failure":
                await _until(lambda: "pay" in flow.calls)
            return await ctx.parallel(flow.call("side"), key=keys[0])

        async def flows() -> Any:
            if how == "gather":
                return await asyncio.gather(side(), ctx.step("pay", pay))
            if how == "await_later":
                paid = asyncio.create_task(ctx.step("pay", pay))
                return [await asyncio.create_task(side()), await paid]
            async with asyncio.TaskGroup() as tasks:
                each = [tasks.create_task(side()), tasks.create_task(ctx.step("pay", pay))]
            return [task.result() for task in each]

        return await (ctx.step("outer", flows) if in_step else flows())

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    keys[0] = "side"
    await karu.workflow.retry(run_id)
    await flow.work()
    run = await flow.status(run_id)
    assert (run.status, run.result) == ("completed", [["side"], "pay"])


async def test_a_refused_group_keeps_a_failure_that_was_handled_before(flow: Harness) -> None:
    keys: list[str | None] = [None]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            return await ctx.step("pay", pay)
        except StepFailedError:
            return await asyncio.gather(ctx.parallel(flow.call("refund"), key=keys[0]))

    pay = flow.call("pay", OSError("down"))
    run_id = await flow.start(body)
    await flow.work()
    assert "without a key=" in ((await flow.status(run_id)).error or "")
    keys[0] = "refund"
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == [["refund"]]
    assert flow.calls == ["pay", "refund"]


@pytest.mark.parametrize("child_first", [True, False])
async def test_one_retry_is_enough_when_a_child_was_cancelled_next_to_a_refused_group(
    flow: Harness, child_first: bool
) -> None:
    keys: list[str | None] = [None]
    is_cancelled = False

    async def child(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.wait_for_signal("go")
        return "child"

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def side() -> list[Any]:
            if not is_cancelled:
                return []  # so that the child gets to wait first
            return await ctx.parallel(flow.call("side"), key=keys[0])

        flows = [side(), ctx.child("replay.child", key="kid")]
        return await asyncio.gather(*(reversed(flows) if child_first else flows))

    flow.define("replay.child", child)
    run_id = await flow.start(body)
    await flow.work()
    (child_run,) = [run for run in await karu.workflow.list_runs() if run.id != run_id]
    is_cancelled = True
    await karu.workflow.cancel(child_run.id)
    await flow.work()
    run = await flow.status(run_id)
    assert run.status == "failed"  # not cancelled: it needs a change to its code
    assert "without a key=" in (run.error or "")

    keys[0] = "side"
    await karu.workflow.retry(run_id)
    await flow.work()
    await karu.workflow.signal(child_run.id, "go", None)
    await flow.work()
    expected = [["side"], "child"]
    assert (await flow.status(run_id)).result == (expected[::-1] if child_first else expected)


async def test_a_run_cancelled_next_to_a_refused_group_stays_cancelled(flow: Harness) -> None:
    keys: list[str | None] = [None]
    runs: list[str] = []

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def busy() -> str:
            if not flow.calls:
                flow.calls.append("busy")
                await karu.workflow.cancel(runs[0])
                await asyncio.sleep(0.05)
            return "busy"

        async def side() -> list[Any]:
            await _until(lambda: "busy" in flow.calls)
            return await ctx.parallel(flow.call("side"), key=keys[0])

        return await asyncio.gather(side(), ctx.step("busy", busy))

    runs.append(await flow.start(body))
    await flow.work()
    assert (await flow.status(runs[0])).status == "cancelled"
    keys[0] = "side"
    await karu.workflow.retry(runs[0])
    await flow.work()
    assert (await flow.status(runs[0])).result == [["side"], "busy"]


@pytest.mark.parametrize("body_first", [True, False])
@pytest.mark.parametrize("keys", [(None, None), ("1", None), ("1", "2")])
async def test_an_older_run_never_gives_the_workflow_the_results_of_another_flow(
    flow: Harness, body_first: bool, keys: tuple[str | None, str | None]
) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        side = asyncio.create_task(ctx.parallel(flow.call("side"), key=keys[0]))
        if not body_first:
            await asyncio.wait({side})
        own = await ctx.parallel(flow.call("own"), key=keys[1])
        await ctx.step("ship", flow.call(f"ship {own}"))
        await asyncio.wait({side})
        return own

    run_id = await flow.start(body)
    await _save_as_before(
        flow, run_id, "parallel:1:branch_0=the-side", "parallel:2:branch_0=the--own"
    )
    await flow.work()
    run = await flow.status(run_id)
    if keys == ("1", "2"):
        assert run.result == ["the--own"]
        assert flow.calls == ["ship ['the--own']"]
    else:
        assert run.status == "failed"
        assert "key=" in (run.error or "")
        assert flow.calls == []


async def test_a_run_from_before_keys_goes_on_with_its_groups(flow: Harness) -> None:
    fail = [True]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        first = await ctx.parallel(flow.call("first"), ("x", flow.call("x")))
        return first + await ctx.parallel(flow.call("second"), broken)

    def broken() -> str:
        if fail[0]:
            raise OSError("down")
        return "fixed"

    run_id = await flow.start(body)
    await _save_as_before(
        flow,
        run_id,
        "parallel:1:branch_0=saved--1",
        "parallel:1:name:x=saved--x",
        "parallel:2:branch_0=saved--2",
    )
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    fail[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == ["saved--1", "saved--x", "saved--2", "fixed"]
    assert flow.calls == []


@pytest.mark.parametrize("keys", [("a", "a"), ("1", None), (None, "1")])
async def test_a_group_key_is_used_once(flow: Harness, keys: tuple[str | None, ...]) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        for index, key in enumerate(keys):
            await ctx.parallel((f"branch-{index}", flow.call(f"{index}")), key=key)

    run_id = await flow.start(body)
    await flow.work()
    assert "is used twice" in ((await flow.status(run_id)).error or "")
    assert flow.calls == ["0"]


async def test_group_keys_with_colons_stay_apart(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        first = await ctx.parallel(("name:y", flow.call("one")), key="x")
        return first + await ctx.parallel(("y", flow.call("two")), key="x:name")

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).result == ["one", "two"]


async def test_cleanup_next_to_a_wait_does_not_fail_the_run(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def charge() -> None:
            await ctx.parallel(flow.call("charge"), key="charge")
            await asyncio.sleep(0.05)

        try:
            await asyncio.gather(charge(), ctx.sleep(30))
        finally:
            await ctx.parallel(flow.call("clean"))
        return "done"

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "waiting"
    await flow.work(later=31)
    assert (await flow.status(run_id)).result == "done"
    assert flow.calls == ["charge", "clean"]


@pytest.mark.parametrize("op", ["child", "uuid", "now", "claim_token", "resume_url", "drain"])
@pytest.mark.parametrize("how", ["gather", "create_task", "task_group"])
async def test_order_dependent_operations_in_another_task_need_a_key(
    flow: Harness, op: str, how: str
) -> None:
    async def kid(ctx: WorkflowContext, payload: dict[str, Any]) -> str:
        return "kid"

    async def invoke(ctx: WorkflowContext, key: str | None) -> Any:
        if op == "child":
            return await ctx.child("replay.kid", key=key)
        if op == "uuid":
            return await ctx.uuid(key=key)
        if op == "now":
            return (await ctx.now(key=key)).isoformat()
        if op == "claim_token":
            return await ctx.claim_token("go", key=key)
        if op == "resume_url":
            return await ctx.resume_url("go", "ok", key=key)
        return await ctx.inbox("notes").drain(key=key)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def side() -> Any:
            with contextlib.suppress(BaseException):
                return await invoke(ctx, None)
            await ctx.step("after-side", flow.call("after-side"))
            return "caught"

        if how == "gather":
            await asyncio.gather(side(), return_exceptions=True)
        elif how == "create_task":
            task = asyncio.create_task(side())
            await asyncio.wait({task})
            task.exception()
        else:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(side())
        await ctx.step("after", flow.call("after"))
        return "done"

    flow.define("replay.kid", kid)
    run_id = await flow.start(body)
    await flow.work()
    run = await flow.status(run_id)
    assert run.status == "failed"
    assert "without a key=" in (run.error or "")
    assert flow.calls == []


@pytest.mark.parametrize("op", ["child", "uuid", "now", "claim_token", "drain"])
async def test_keyed_operations_keep_their_results_when_side_by_side_order_flips(
    flow: Harness, op: str
) -> None:
    flip = [False]

    async def kid(ctx: WorkflowContext, payload: dict[str, Any]) -> str:
        return str(payload["tag"])

    async def invoke(ctx: WorkflowContext, tag: str) -> Any:
        if op == "child":
            return await ctx.child("replay.kid", {"tag": tag}, key=tag)
        if op == "uuid":
            return await ctx.uuid(key=tag)
        if op == "now":
            return (await ctx.now(key=tag)).isoformat()
        if op == "claim_token":
            return await ctx.claim_token("go", key=tag)
        return await ctx.inbox("notes").drain(key=tag)

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def one(tag: str) -> Any:
            if (tag == "a") == flip[0]:
                await asyncio.sleep(0)
            return await invoke(ctx, tag)

        a, b = await asyncio.gather(one("a"), one("b"))
        await ctx.sleep(30)
        return [a, b]

    flow.define("replay.kid", kid)
    run_id = await flow.start(body)
    if op == "drain":
        await karu.workflow.signal(run_id, "notes", "first")
    await flow.work()
    assert (await flow.status(run_id)).status == "waiting"
    first_turn_events = {
        ev.key: ev.decode_payload()
        for ev in await karu.workflow.history(run_id)
        if ev.kind in ("child", "uuid", "now", "claim_token", "signal_drain")
    }
    flip[0] = True
    await flow.work(later=31)
    run = await flow.status(run_id)
    assert run.status == "completed"
    if op == "child":
        assert run.result == ["a", "b"]
    elif op == "drain":
        assert run.result == [first_turn_events["a"], first_turn_events["b"]]
    else:
        assert run.result == [first_turn_events["a"], first_turn_events["b"]]


async def test_older_run_with_auto_numbered_uuid_continues_with_its_history_key(
    flow: Harness,
) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        return await asyncio.gather(ctx.uuid(key="uuid:1"), ctx.uuid(key="uuid:2"))

    run_id = await flow.start(body)
    await flow.manager.store.record_event(run_id, "uuid", "uuid:1", "saved-1")
    await flow.manager.store.record_event(run_id, "uuid", "uuid:2", "saved-2")
    await flow.work()
    assert (await flow.status(run_id)).result == ["saved-1", "saved-2"]


@pytest.mark.parametrize("in_step", [False, True])
async def test_retry_keeps_an_already_handled_failure_when_a_new_step_before_it_fails(
    flow: Harness, in_step: bool
) -> None:
    deployed = ["old"]
    check_down = [True]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def flows() -> Any:
            if deployed[-1] == "new":
                await ctx.step(
                    "check",
                    flow.call("check", OSError("down") if check_down[0] else None),
                )
            try:
                await ctx.step("pay", flow.call("pay", OSError("declined")))
            except StepFailedError:
                await ctx.step("refund", flow.call("refund"))
            return await ctx.wait_for_signal("ok")

        return await (ctx.step("outer", flows) if in_step else flows())

    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "waiting"

    deployed.append("new")
    await karu.workflow.signal(run_id, "ok", "yes")
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"

    check_down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    run = await flow.status(run_id)
    assert (run.status, run.result) == ("completed", "yes")
    assert flow.calls.count("pay") == 1
    assert flow.calls.count("refund") == 1
    assert flow.calls.count("check") == 2


async def test_retry_after_a_refused_group_keeps_earlier_handled_failure_when_main_runs_first(
    flow: Harness,
) -> None:
    deployed: list[str] = ["old"]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def main() -> Any:
            try:
                await ctx.step("pay", flow.call("pay", OSError("declined")))
            except StepFailedError:
                await ctx.step("refund", flow.call("refund"))
            return await ctx.wait_for_signal("ok")

        if deployed[-1] == "old":
            return await main()
        key = "note" if deployed[-1] == "keyed" else None
        answer, _ = await asyncio.gather(main(), ctx.parallel(flow.call("notify"), key=key))
        return answer

    run_id = await flow.start(body)
    await flow.work()
    deployed.append("broken")
    await karu.workflow.signal(run_id, "ok", "yes")
    await flow.work()
    assert (await flow.status(run_id)).status == "failed"
    deployed.append("keyed")
    await karu.workflow.retry(run_id)
    await flow.work()
    assert (await flow.status(run_id)).result == "yes"
    assert flow.calls.count("pay") == 1


@pytest.mark.parametrize("extra_step_after_failure", [False, True])
async def test_one_retry_undoes_an_earlier_unhandled_failure_beside_a_refused_group(
    flow: Harness, extra_step_after_failure: bool
) -> None:
    keys: list[str | None] = [None]
    pay_down = [True]

    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        async def side() -> list[Any]:
            if extra_step_after_failure:
                await ctx.step("other", flow.call("other"))
            return await ctx.parallel(flow.call("side"), key=keys[0])

        return await asyncio.gather(
            ctx.step("pay", flow.call("pay", OSError("down") if pay_down[0] else None)),
            side(),
        )

    run_id = await flow.start(body)
    # Simulate an earlier turn that saved pay's failure (and optionally a sibling step after it)
    # before ending without recording run_failed.
    await flow.manager.store.record_event(
        run_id,
        "step_failed",
        "pay #1",
        {
            "step": "pay",
            "error": "OSError: down",
            "final": True,
            "fatal": False,
            "cancelled": False,
            "retry_at": karu.dates.now().isoformat(),
            "undoes": (),
            "scope": "",
            "path": "pay > ",
        },
    )
    if extra_step_after_failure:
        await flow.manager.store.record_event(run_id, "step", "other", "other")

    await flow.work()
    run = await flow.status(run_id)
    assert run.status == "failed"
    assert "without a key=" in (run.error or "")

    keys[0] = "side"
    pay_down[0] = False
    await karu.workflow.retry(run_id)
    await flow.work()
    run = await flow.status(run_id)
    assert (run.status, run.result) == ("completed", ["pay", ["side"]])


async def test_inspect_leaves_out_the_input_that_a_validation_error_quotes(flow: Harness) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        TypeAdapter(int).validate_python("t0ps3cret")

    run_id = await flow.start(body, {"api_token": "t0ps3cret"})
    await flow.work()
    assert "t0ps3cret" in str((await flow.status(run_id)).error)
    result = await flow.client.command().run("workflow:inspect", run_id)
    assert "int_parsing" in result.output
    assert "t0ps3cret" not in result.output
