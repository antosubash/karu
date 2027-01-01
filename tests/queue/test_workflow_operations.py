"""Workflow resume links, lifecycle events, workflow:recover and workflow:prune."""

from __future__ import annotations

import asyncio
import io
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import karu
from karu import App, Options, Routes
from karu.config.env import read_testing_env
from karu.config.models import LogConfig
from karu.crypt import generate_key
from karu.log import create_logger
from karu.mail import Email
from karu.middleware.base import MiddlewareStacks
from karu.queue import MemoryDriver, Worker
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.testing import TestClient
from karu.workflow import (
    InvalidClaimTokenError,
    RunCancelled,
    RunCompleted,
    RunFailed,
    Workflow,
    WorkflowContext,
    WorkflowNotFoundError,
    resume_routes,
    workflows_migration,
)

STORES = pytest.mark.parametrize("store_kind", ["memory", "database"])
calls: list[str] = []
links: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _reset() -> None:
    calls.clear()
    links.clear()


class Approval(Workflow):
    name = "ops.approval"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        approve = await ctx.resume_url("decision", {"ok": True}, label="Approve <it>")
        reject = await ctx.resume_url("decision", {"ok": False}, label="Reject", ttl=60)
        links.update(approve=approve, reject=reject)

        async def _send() -> None:
            app = karu.require_app()
            body = f'<a href="{approve}">Approve</a>'
            await app.mail.to("boss@example.com").send(Email().subject("Approve?").html(body))

        await ctx.step("email", _send)
        return await ctx.wait_for_signal("decision")


class Napper(Workflow):
    name = "ops.napper"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.step("before", lambda: calls.append("before"))
        await ctx.sleep(60)
        await ctx.step("after", lambda: calls.append("after"))
        if payload.get("fail"):
            raise RuntimeError("no luck")
        return "rested"


class Parent(Workflow):
    name = "ops.parent"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        first = await ctx.child(Napper)
        await ctx.wait_for_signal("continue")
        return first


@asynccontextmanager
async def _running_app(
    tmp_path: Path, store_kind: str, **options: Any
) -> AsyncGenerator[tuple[TestClient, MemoryDriver]]:
    queue = MemoryDriver()
    options.setdefault("routes", Routes(api=lambda r: resume_routes(r)))
    app = App(
        Options(
            env=read_testing_env(
                {
                    "APP_KEY": generate_key(),
                    "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'wf.db'}",
                    "QUEUE_DRIVER": "memory",
                    "WORKFLOW_STORE": store_kind,
                }
            ),
            migrations=(workflows_migration(),),
            workflows=(Approval, Napper, Parent),
            queue_connections={"memory": queue},
            **options,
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


# --- Resume links ---


@STORES
async def test_link_in_a_sent_email_completes_the_run(tmp_path: Path, store_kind: str) -> None:
    async with _running_app(tmp_path, store_kind) as (client, _):
        rid = await karu.workflow.start(Approval)
        with client.fake_mail() as mail:
            await _drain(client)
            html = mail.sent_messages()[0].html or ""
        found = re.search(r'href="([^"]+)"', html)
        assert found is not None
        link = found.group(1)

        # A mail scanner opening the link changes nothing.
        assert (await client.head(link)).status_code == 200
        page = await client.get(link)
        assert page.status_code == 200
        assert "Approve &lt;it&gt;" in page.text
        assert page.headers["cache-control"] == "no-store"
        assert page.headers["referrer-policy"] == "no-referrer"
        await _drain(client)
        assert (await karu.workflow.status(rid)).status == "waiting"

        assert (await client.post(link)).status_code == 202
        await _drain(client)
        run = await karu.workflow.status(rid)
        assert (run.status, run.result) == ("completed", {"ok": True})

        assert (await client.get(link)).status_code == 404
        assert (await client.post(links["reject"])).status_code == 404


async def test_link_token_stays_out_of_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _fail(token: str) -> None:
        raise RuntimeError("database is down")

    stream = io.StringIO()
    logger = create_logger(LogConfig(level="debug", format="json"), stream=stream)
    async with _running_app(tmp_path, "memory", logger=logger) as (client, _):
        await karu.workflow.start(Approval)
        with client.fake_mail():
            await _drain(client)
        stream.truncate(0)
        assert (await client.get(links["approve"])).status_code == 200
        monkeypatch.setattr(client.app.workflows, "check_resume_link", _fail)
        assert (await client.get(links["approve"])).status_code == 500

    logged = stream.getvalue()
    assert "http.request" in logged
    assert "database is down" in logged
    assert re.split(r"[/=]", links["approve"])[-1] not in logged


async def test_bad_expired_and_unknown_links(tmp_path: Path) -> None:
    async with _running_app(tmp_path, "memory") as (client, _):
        rid = await karu.workflow.start(Approval)
        with client.fake_mail():
            await _drain(client)
        base, token = links["approve"].split("?token=")
        version, payload, mac = token.split(".")
        forged = f"{base}?token={version}.{payload}.{'A' * len(mac)}"
        assert (await client.get(forged)).status_code == 403
        assert (await client.post(forged)).status_code == 403
        assert (await client.post(f"{base}?token=nonsense")).status_code == 403
        assert (await client.get(base)).status_code == 403

        # A link can't be used as a claim token, which would let its holder choose the value.
        with pytest.raises(InvalidClaimTokenError):
            await karu.workflow.resume_with_token(token, {"ok": "anything"})

        client.travel(timedelta(seconds=61))
        assert (await client.post(links["reject"])).status_code == 403
        assert (await client.get(links["approve"])).status_code == 200

        await client.app.workflows.prune(older_than=timedelta(0))  # keeps the active run
        await karu.workflow.cancel(rid)
        with pytest.raises(WorkflowNotFoundError):
            await karu.workflow.resume_with_link(token)
        await client.app.workflows.prune(older_than=timedelta(0))
        assert (await client.post(links["approve"])).status_code == 404


async def test_confirmation_form_works_behind_csrf_protection(tmp_path: Path) -> None:
    def _middleware(stacks: MiddlewareStacks) -> None:
        stacks.web.append(EncryptCookies(), StartSession(), ValidateCSRFToken())

    routes = Routes(web=lambda r: resume_routes(r, path="/approvals"))
    async with _running_app(tmp_path, "memory", routes=routes, middleware=_middleware) as (
        client,
        _,
    ):
        rid = await karu.workflow.start(Approval)
        with client.fake_mail():
            await _drain(client)
        page = await client.get(links["approve"])
        found = re.search(r'name="_token" value="([^"]+)"', page.text)
        assert found is not None
        assert (await client.post(links["approve"])).status_code == 419
        sent = await client.post(links["approve"], data={"_token": found.group(1)})
        assert sent.status_code == 202
        await _drain(client)
        assert (await karu.workflow.status(rid)).status == "completed"


async def test_resume_url_without_the_route_names_the_fix(tmp_path: Path) -> None:
    async with _running_app(tmp_path, "memory", routes=Routes()) as (client, _):
        rid = await karu.workflow.start(Approval)
        await _drain(client)
        assert "resume_routes" in ((await karu.workflow.status(rid)).error or "")


async def test_resume_route_works_inside_a_named_group(tmp_path: Path) -> None:
    def _routes(r: Any) -> None:
        r.prefix("/admin").name("admin.").group(resume_routes)

    async with _running_app(tmp_path, "memory", routes=Routes(api=_routes)) as (client, _):
        rid = await karu.workflow.start(Approval)
        await _drain(client)
        assert "/admin/workflows/resume?token=" in links["approve"]
        assert (await client.post(links["approve"])).status_code == 202
        await _drain(client)
        assert (await karu.workflow.status(rid)).status == "completed"


# --- Events ---


@STORES
async def test_one_event_each_time_a_run_ends(tmp_path: Path, store_kind: str) -> None:
    async with _running_app(tmp_path, store_kind) as (client, _):
        seen: list[Any] = []
        for event in (RunCompleted, RunFailed, RunCancelled):
            client.app.events.listen(event, seen.append)
        done = await karu.workflow.start(Napper)
        failed = await karu.workflow.start(Napper, {"fail": True})
        stopped = await karu.workflow.start(Napper)
        await _drain(client)
        assert seen == []

        await karu.workflow.cancel(stopped)
        await karu.workflow.cancel(stopped)
        assert len(seen) == 1
        assert isinstance(seen[0], RunCancelled)
        assert (seen[0].run_id, seen[0].workflow_name, seen[0].reason) == (
            stopped,
            "ops.napper",
            None,
        )
        assert seen[0].duration_ms is not None and seen[0].duration_ms >= 0.0

        client.travel(timedelta(seconds=60))
        await _drain(client)
        completed, errored = sorted(seen[1:], key=lambda e: type(e).__name__)
        assert isinstance(completed, RunCompleted)
        assert (completed.run_id, completed.workflow_name) == (done, "ops.napper")
        assert completed.duration_ms is not None and completed.duration_ms >= 60000.0
        assert isinstance(errored, RunFailed)
        assert (errored.run_id, errored.workflow_name, errored.error) == (
            failed,
            "ops.napper",
            "RuntimeError: no luck",
        )
        assert errored.duration_ms is not None and errored.duration_ms >= 60000.0

        await karu.workflow.retry(failed)
        await _drain(client)
        assert len(seen) == 4


async def test_event_is_sent_when_the_parent_cannot_be_woken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*_: Any) -> None:
        raise ConnectionError("queue is down")

    async with _running_app(tmp_path, "memory") as (client, queue):
        seen: list[Any] = []
        client.app.events.listen(RunCancelled, seen.append)
        await karu.workflow.start(Parent)
        await _drain(client)
        store = client.app.workflows.store
        child = next(r for r in await store.list_runs() if r.parent_run_id is not None)
        with monkeypatch.context() as patch:
            patch.setattr(queue, "push", refuse)
            with pytest.raises(ConnectionError):
                await karu.workflow.cancel(child.id)
        assert len(seen) == 1
        assert isinstance(seen[0], RunCancelled)
        assert (seen[0].run_id, seen[0].workflow_name, seen[0].reason) == (
            child.id,
            "ops.napper",
            None,
        )
        assert seen[0].duration_ms is not None and seen[0].duration_ms >= 0.0


async def test_a_failing_listener_does_not_undo_the_run(tmp_path: Path) -> None:
    async with _running_app(tmp_path, "memory") as (client, _):

        def _broken(_: RunCancelled) -> None:
            raise RuntimeError("listener bug")

        client.app.events.listen(RunCancelled, _broken)
        rid = await karu.workflow.start(Napper)
        assert (await karu.workflow.cancel(rid)).status == "cancelled"


async def test_event_waits_for_the_transaction(tmp_path: Path) -> None:
    async with _running_app(tmp_path, "database") as (client, _):
        seen: list[Any] = []
        client.app.events.listen(RunCancelled, seen.append)
        rid = await karu.workflow.start(Napper)
        with pytest.raises(RuntimeError, match="undo"):
            async with client.app.db.transaction():
                await karu.workflow.cancel(rid)
                raise RuntimeError("undo")
        assert seen == []
        async with client.app.db.transaction():
            await karu.workflow.cancel(rid)
            assert seen == []
        assert len(seen) == 1
        assert isinstance(seen[0], RunCancelled)
        assert (seen[0].run_id, seen[0].workflow_name, seen[0].reason) == (
            rid,
            "ops.napper",
            None,
        )
        assert seen[0].duration_ms is not None and seen[0].duration_ms >= 0.0


def test_workflow_event_duration_handles_missing_and_skewed_timestamps() -> None:
    from datetime import UTC, datetime

    from karu.workflow.events import _event_for
    from karu.workflow.types import WorkflowRun

    t0 = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)
    no_end = WorkflowRun(id="r1", name="ops.a", status="completed", payload={}, created_at=t0)
    assert _event_for(no_end) == RunCompleted("r1", "ops.a", duration_ms=None)

    skewed = WorkflowRun(
        id="r2",
        name="ops.a",
        status="failed",
        payload={},
        error="boom",
        created_at=t0,
        completed_at=t0 - timedelta(seconds=5),
    )
    assert _event_for(skewed) == RunFailed("r2", "ops.a", "boom", duration_ms=0.0)


# --- workflow:recover and workflow:prune ---


@STORES
async def test_recover_twice_runs_each_step_once(tmp_path: Path, store_kind: str) -> None:
    async with _running_app(tmp_path, store_kind) as (client, queue):
        never_started = await karu.workflow.start(Napper)
        await queue.clear()
        assert await client.app.workflows.recover() == 0  # just started, so not overdue yet
        client.travel(timedelta(seconds=60))
        assert await client.app.workflows.recover() == 1
        assert await client.app.workflows.recover() == 0
        await _drain(client)
        assert calls == ["before"]

        await queue.clear()  # loses the wake-up from the sleep
        client.travel(timedelta(seconds=120))
        assert await client.app.workflows.recover() == 1
        client.travel(timedelta(seconds=60))
        assert await client.app.workflows.recover() == 1  # still not picked up: a second wake-up
        assert await queue.size() == 2
        await _drain(client)
        assert calls == ["before", "after"]
        assert (await karu.workflow.status(never_started)).result == "rested"
        client.travel(timedelta(hours=1))
        assert await client.app.workflows.recover() == 0


class LongNap(Workflow):
    name = "ops.long_nap"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        await ctx.sleep(86400)
        await ctx.wait_for_signal("go", timeout=3600)
        await ctx.sleep(86400)
        return "rested"


@STORES
async def test_extra_wake_ups_do_not_multiply(tmp_path: Path, store_kind: str) -> None:
    async with _running_app(tmp_path, store_kind) as (client, queue):
        client.app.workflows.register(LongNap)
        rid = await karu.workflow.start(LongNap)
        for _ in range(5):  # the workers are behind, so each sweep adds a job
            client.travel(timedelta(minutes=5))
            assert await client.app.workflows.recover() == 1
        assert await queue.size() == 6
        await _drain(client)
        assert await queue.size() == 1

        client.travel(timedelta(days=1))
        await _drain(client)
        assert (await karu.workflow.status(rid)).waiting_signal == "go"
        await karu.workflow.signal(rid, "go")
        await karu.workflow.signal(rid, "go")
        await _drain(client)
        client.travel(timedelta(hours=2))  # the timeout of the finished wait
        await _drain(client)
        assert await queue.size() == 1
        client.travel(timedelta(days=1))
        await _drain(client)
        assert (await karu.workflow.status(rid)).result == "rested"


@STORES
async def test_a_lost_worker_never_loses_the_timer(
    tmp_path: Path, store_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def die(*_: Any, **__: Any) -> None:
        raise asyncio.CancelledError

    async with _running_app(tmp_path, store_kind) as (client, queue):
        rid = await karu.workflow.start(Napper)
        await queue.clear()
        manager = client.app.workflows
        with monkeypatch.context() as patch:
            patch.setattr(type(manager.store), "transition_status", die)
            with pytest.raises(asyncio.CancelledError):
                await manager.run_once(rid)
        assert await queue.size() == 1
        client.travel(timedelta(seconds=120))
        await _drain(client)
        assert (await karu.workflow.status(rid)).result == "rested"


class TimedWait(Workflow):
    name = "ops.timed_wait"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        if "nap" in payload:
            await ctx.sleep(payload["nap"])
            return "rested"
        return await ctx.wait_for_signal("go", timeout=3600)


@STORES
@pytest.mark.parametrize("failures", [1, 3])
@pytest.mark.parametrize("payload", [{"nap": 4}, {"nap": 60}, {}])
async def test_a_failed_push_does_not_strand_the_run(
    tmp_path: Path,
    store_kind: str,
    failures: int,
    payload: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _running_app(tmp_path, store_kind) as (client, queue):
        client.app.workflows.register(TimedWait)
        rid = await karu.workflow.start(TimedWait, payload)
        push, left = queue.push, [failures]

        async def flaky(*args: Any, **kwargs: Any) -> Any:
            if left[0]:
                left[0] -= 1
                raise ConnectionError("queue is down")
            return await push(*args, **kwargs)

        monkeypatch.setattr(queue, "push", flaky)
        for _ in range(4):  # the job's own retries
            await _drain(client)
            client.travel(timedelta(seconds=10))
        # A nap of 4 seconds is over by the first retry, so it needs no second push.
        assert left == [0] or payload == {"nap": 4}
        if failures == 3 and payload == {"nap": 60}:
            client.travel(timedelta(seconds=120))
            assert await client.app.workflows.recover() == 1
            await _drain(client)
        if not payload:
            await karu.workflow.signal(rid, "go", "yes")
        client.travel(timedelta(seconds=120))
        await _drain(client)
        run = await karu.workflow.status(rid)
        assert (run.status, run.result) == ("completed", "rested" if payload else "yes")


@STORES
async def test_recover_wakes_a_parent_whose_child_finished(tmp_path: Path, store_kind: str) -> None:
    async with _running_app(tmp_path, store_kind) as (client, queue):
        rid = await karu.workflow.start(Parent)
        await _drain(client)
        client.travel(timedelta(seconds=60))
        store = client.app.workflows.store
        child = next(r for r in await store.list_runs() if r.parent_run_id == rid)
        # The child finishes, but its worker dies before waking the parent.
        await store.transition_status(
            child.id,
            "completed",
            expected_statuses=("waiting",),
            result="rested",
            now=client.app.clock.now(),
        )
        await queue.clear()
        client.travel(timedelta(seconds=60))
        assert await client.app.workflows.recover() == 1
        await _drain(client)
        assert (await karu.workflow.status(rid)).waiting_signal == "continue"


@STORES
async def test_parent_survives_pruning_after_its_child_finishes(
    tmp_path: Path, store_kind: str
) -> None:
    async with _running_app(tmp_path, store_kind) as (client, _):
        rid = await karu.workflow.start(Parent)
        await _drain(client)
        client.travel(timedelta(seconds=60))
        await _drain(client)
        client.travel(timedelta(days=3))
        assert await client.app.workflows.prune() == 0

        await karu.workflow.signal(rid, "continue")
        await _drain(client)
        assert (await karu.workflow.status(rid)).result == "rested"
        assert await client.app.workflows.prune() == 0
        client.travel(timedelta(hours=25))
        assert await client.app.workflows.prune() == 2
        with pytest.raises(WorkflowNotFoundError):
            await karu.workflow.status(rid)


async def test_commands(tmp_path: Path) -> None:
    async with _running_app(tmp_path, "memory") as (client, queue):
        rid = await karu.workflow.start(Napper)
        await queue.clear()
        client.travel(timedelta(minutes=5))
        result = await client.command().run("workflow:recover")
        assert result.exit_code == 0
        assert "Re-queued 1 workflow run(s)." in result.output
        await karu.workflow.cancel(rid)
        client.travel(timedelta(hours=2))
        assert "Deleted 0" in (await client.command().run("workflow:prune")).output
        for bad in ("soon", "-1", "nan", "inf"):
            assert (await client.command().run("workflow:prune", f"--hours={bad}")).exit_code == 2
        assert "Deleted 1" in (await client.command().run("workflow:prune", "--hours", "1")).output


async def test_negative_ages_are_refused(tmp_path: Path) -> None:
    async with _running_app(tmp_path, "memory") as (client, _):
        with pytest.raises(ValueError, match="older_than"):
            await client.app.workflows.prune(older_than=timedelta(-1))
        with pytest.raises(ValueError, match="grace"):
            await client.app.workflows.recover(grace=timedelta(-1))
