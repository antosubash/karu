"""Workflow turns take the same path on every replay, whatever fails, waits or is cancelled."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import karu
from karu import App, Options
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.queue import MemoryDriver, Worker
from karu.testing import TestClient
from karu.workflow import (
    StepFailedError,
    Workflow,
    WorkflowCancelledError,
    WorkflowContext,
    WorkflowError,
    WorkflowRun,
    workflows_migration,
)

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
    assert sorted(flow.calls) == ["a", "b"]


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


# --- A store or queue that is down ---


async def test_a_store_error_repeats_the_turn_instead_of_failing_the_run(
    flow: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        try:
            await ctx.step("charge", flow.call("charge"))
            return await ctx.step("ship", flow.call("ship"))
        except Exception:
            return await ctx.step("refund", flow.call("refund"))

    store = flow.manager.store
    record, left = store.record_event, [1]

    async def flaky(run_id: str, kind: str, key: str, *args: Any, **kwargs: Any) -> Any:
        if key == "ship" and left[0]:
            left[0] -= 1
            raise ConnectionError("db blip")
        return await record(run_id, kind, key, *args, **kwargs)

    monkeypatch.setattr(store, "record_event", flaky)
    run_id = await flow.start(body)
    await flow.work()
    assert (await flow.status(run_id)).status == "pending"
    await flow.work(later=2)
    assert (await flow.status(run_id)).result == "ship"
    assert flow.calls == ["charge", "ship", "ship"]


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
