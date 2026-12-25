"""What the first page says needs attention."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from admin_app import Browser, app_options, signed_in
from karu import db, workflow
from karu.queue import JobEnvelope, MemoryDriver, job
from karu.schedule import Schedule
from karu.workflow import Workflow, WorkflowContext, workflows_migration

from karu_admin import AdminPackage, anyone, attention
from karu_admin.rules import no_one

FINE = "Nothing right now."


class Order(Workflow):
    """Fails."""

    name = "order"

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        raise workflow.FatalStepError("card refused")


@job(name="send_mail")
async def send_mail() -> None: ...


def _broken() -> None:
    raise ValueError("no backup")


def _tasks(s: Schedule) -> None:
    s.call(_broken).every_minute().name("backup")


@asynccontextmanager
async def _open(
    can_operate: Any = anyone, url: str = "sqlite+aiosqlite:///:memory:"
) -> AsyncGenerator[Browser]:
    panel = AdminPackage(can_enter=anyone, can_operate=can_operate)
    options = dataclasses.replace(
        app_options(
            panel,
            workflows_migration(),
            DB_URL=url,
            QUEUE_DRIVER="memory",
            WORKFLOW_STORE="database",
        ),
        queue_connections={"memory": MemoryDriver()},
        schedule=_tasks,
        jobs=(send_mail,),
        workflows=(Order,),
    )
    async with signed_in(options) as client:
        yield client


async def _fail_a_job(client: Browser) -> None:
    driver = client.app.queue.use("memory")
    await driver.push(JobEnvelope(id="", job_name="send", payload={}))
    await driver.fail(*await driver.pop(("default",)), ValueError("no"), connection="memory")


async def test_a_healthy_app_needs_nothing(database: str) -> None:
    async with _open(url=database) as client:
        (await client.get("/admin")).assert_ok().assert_see_text(FINE)


async def test_every_problem_leads_to_its_page(database: str) -> None:
    async with _open(url=database) as client:
        await _fail_a_job(client)
        await client.app.schedule.run_task(client.app, client.app.schedule.tasks[0])
        run_id = await workflow.start(Order)
        await client.app.workflows.run_once(run_id)
        page = (await client.get("/admin")).assert_ok().assert_dont_see(FINE)
        page.assert_see_text("1 failed job").assert_see('href="/admin/jobs"')
        page.assert_see_text("The last run of 1 scheduled task failed.")
        page.assert_see('href="/admin/schedule"').assert_dont_see("is late")
        page.assert_see_text("1 workflow run failed in the last 7 days.")
        page.assert_see('href="/admin/workflows?status=failed"')
        client.travel(timedelta(days=8))
        (await client.get("/admin")).assert_dont_see("in the last 7 days")


async def test_late_tasks_and_runs_without_a_worker(database: str) -> None:
    async with _open(url=database) as client:
        await client.app.schedule.run_due(client.app)
        run_id = await workflow.start(Order)
        # As when the process of the worker is killed in the middle of the run.
        await db.table("workflow_runs").where("id", run_id).update({"status": "running"})
        client.travel(timedelta(hours=3))
        await client.app.workflows.recover()
        page = await client.get("/admin")
        page.assert_see_text("1 scheduled task is late. Is schedule:work running?")
        page.assert_see_text("Some workflow runs lost their worker halfway.")


async def test_a_queue_that_no_worker_reads() -> None:
    async with _open() as client:
        await client.app.queue.dispatch(send_mail(), queue="mail")
        client.travel(timedelta(minutes=4))
        (await client.get("/admin")).assert_see_text(FINE)
        client.travel(timedelta(minutes=2))
        page = await client.get("/admin")
        page.assert_see_text("Jobs have waited for more than 5 minutes on 1 queue: mail.")


async def test_old_and_many_runs_are_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(attention, "_BATCH", 2)
    async with _open() as client:
        lost, *others = [await workflow.start(Order) for _number in range(6)]
        for run_id in others:  # held by a worker
            assert await client.app.workflows.store.claim_run(run_id)
        (await client.get("/admin")).assert_see_text(FINE)
        await db.table("workflow_runs").where("id", lost).update({"status": "running"})
        (await client.get("/admin")).assert_see_text("lost their worker halfway")
        await db.table("workflow_runs").update({"status": "failed"})
        (await client.get("/admin")).assert_see_text("6 workflow runs failed in the last 7 days.")


async def test_migrations_that_have_not_run() -> None:
    async with _open() as client:
        await db.table("migrations").where("name", client.app.migrations[-1].name).delete()
        (await client.get("/admin")).assert_see_text("1 migration has not run.")


async def test_a_part_that_is_down_hides_no_other() -> None:
    async with _open() as client:
        await _fail_a_job(client)
        down = ConnectionError("redis://:hunter2@cache")
        with patch.object(client.app.cache.use(), "get", side_effect=down):
            page = (await client.get("/admin")).assert_ok()
        page.assert_see_text("Could not check the cache (ConnectionError).")
        page.assert_dont_see("hunter2").assert_see_text("1 failed job")


async def test_only_operators_see_it(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never() -> list[attention.Problem]:
        raise AssertionError

    monkeypatch.setattr("karu_admin.handlers.dashboard.find_problems", never)
    async with _open(can_operate=no_one) as client:
        (await client.get("/admin")).assert_ok().assert_dont_see("Needs attention")
