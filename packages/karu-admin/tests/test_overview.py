"""What the first page says needs attention."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from admin_app import Browser, app_options, signed_in
from karu import db, workflow
from karu.mail import Address
from karu.queue import JobEnvelope, MemoryDriver, job
from karu.schedule import Schedule
from karu.testing import MailFake
from karu.workflow import Workflow, WorkflowContext, workflows_migration

from karu_admin import AdminPackage, anyone, attention, notices
from karu_admin.notices import mail_new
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
    can_operate: Any = anyone, url: str = "sqlite+aiosqlite:///:memory:", **settings: Any
) -> AsyncGenerator[Browser]:
    panel = AdminPackage(can_enter=anyone, can_operate=can_operate)
    options = dataclasses.replace(
        app_options(
            panel,
            workflows_migration(),
            DB_URL=url,
            QUEUE_DRIVER="memory",
            WORKFLOW_STORE="database",
            **settings,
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
        name = client.app.cache.stores()[0]
        page.assert_see_text(f"Could not check the cache {name} (ConnectionError).")
        page.assert_dont_see("hunter2").assert_see_text("1 failed job")


async def test_only_operators_see_it(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never() -> list[attention.Problem]:
        raise AssertionError

    monkeypatch.setattr("karu_admin.handlers.dashboard.find_problems", never)
    async with _open(can_operate=no_one) as client:
        (await client.get("/admin")).assert_ok().assert_dont_see("Needs attention")


async def test_the_command_lists_problems_and_fails() -> None:
    async with _open() as client:
        done = await client.command().run("admin:check")
        assert (done.exit_code, "Nothing needs attention." in done.output) == (0, True)
        await _fail_a_job(client)
        done = await client.command().run("admin:check")
        assert (done.exit_code, "1 failed job" in done.output) == (1, True)


async def _check(client: Browser, mail: MailFake, to: str = "a@example.com") -> list[str]:
    """Return the texts of what one check mails."""
    before = len(mail.sent_messages())
    done = await client.command().run("admin:check", f"--mail={to}")
    assert done.exit_code == 0, done.output
    return [message.text or "" for message in mail.sent_messages()[before:]]


async def test_the_command_mails_a_problem_once_a_day() -> None:
    async with _open() as client:
        with client.fake_mail() as mail:
            assert await _check(client, mail) == []
            await _fail_a_job(client)
            (text,) = await _check(client, mail)
            assert "- 1 failed job\n  http://localhost" in text
            assert "/admin/jobs" in text
            client.travel(timedelta(hours=12))
            assert await _check(client, mail) == []  # also when nothing looked for long
            client.travel(timedelta(hours=12))
            assert "1 failed job" in (await _check(client, mail))[0]


async def test_more_failures_are_mailed_once_an_hour() -> None:
    async with _open() as client:
        with client.fake_mail() as mail:
            await _fail_a_job(client)
            assert len(await _check(client, mail)) == 1
            await _fail_a_job(client)
            assert await _check(client, mail) == []
            client.travel(timedelta(minutes=61))
            assert "2 failed jobs" in (await _check(client, mail))[0]
            client.travel(timedelta(minutes=61))
            assert await _check(client, mail) == []
            with patch.object(attention, "newest_failed", side_effect=ConnectionError):
                assert "Could not check the failed jobs" in (await _check(client, mail))[0]
            assert await _check(client, mail) == []  # silence for a moment isn't a solution
            with patch.object(attention, "newest_failed", return_value=([], 0)):
                assert await _check(client, mail) == []
            assert "2 failed jobs" in (await _check(client, mail))[0]


async def test_a_queue_that_was_fine_for_long_is_new() -> None:
    receivers = [Address("a@example.com")]
    async with _open() as client:
        with client.fake_mail():
            stuck = attention.Problem("queues.no_worker", "Stuck", about=frozenset({"a:default"}))
            assert await mail_new([stuck], receivers) == 1
            for minutes, mails in ((10, 0), (70, 1)):
                assert await mail_new([], receivers) == 0
                client.travel(timedelta(minutes=minutes))
                assert await mail_new([stuck], receivers) == mails


async def test_another_queue_and_another_receiver_are_new() -> None:
    receivers = [Address("a@example.com")]
    async with _open() as client:
        with client.fake_mail():
            one = attention.Problem("queues.no_worker", "Stuck", about=frozenset({"a:default"}))
            two = dataclasses.replace(one, about=one.about | {"b:default"})
            assert await mail_new([one], receivers) == 1
            assert await mail_new([one], [Address("b@example.com")]) == 1
            assert [await mail_new([two], receivers) for _ in range(2)] == [1, 0]


async def test_two_checks_at_once_mail_once() -> None:
    async with _open() as client:
        await _fail_a_job(client)
        problems = await attention.find_problems()
        receivers = [Address("a@example.com")]
        with client.fake_mail() as mail:
            sent = await asyncio.gather(*(mail_new(problems, receivers) for _ in range(3)))
        assert (sorted(sent), len(mail.sent_messages())) == ([0, 0, 1], 1)


async def test_links_in_the_mail_work_below_a_path() -> None:
    async with _open(APP_URL="https://example.com/shop") as client:
        await _fail_a_job(client)
        with client.fake_mail() as mail:
            (text,) = await _check(client, mail)
        assert "  https://example.com/shop/admin/jobs\n" in text
        assert text.endswith("https://example.com/shop/admin")


@pytest.mark.parametrize("hangs", [False, True])
async def test_the_command_mails_also_when_the_cache_is_down(
    monkeypatch: pytest.MonkeyPatch, hangs: bool
) -> None:
    monkeypatch.setattr(notices, "_CACHE_TIMEOUT", 0.05)
    monkeypatch.setattr(attention, "_TIMEOUT", 0.2)

    async def broken(*_args: Any, **_named: Any) -> None:
        if hangs:
            await asyncio.sleep(60)
        raise ConnectionError

    async with _open() as client:
        store = client.app.cache.use().store
        with client.fake_mail() as mail:
            for method in ("get", "put", "add"):
                monkeypatch.setattr(store, method, broken)
            (text,) = await _check(client, mail)
        assert "Could not check the cache" in text


async def test_the_command_refuses_a_wrong_address() -> None:
    async with _open() as client:
        done = await client.command().run("admin:check", "--mail=nobody")
        assert (done.exit_code, "Invalid email address" in done.output) == (1, True)
