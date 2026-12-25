"""The scheduled tasks, and how their last runs went."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from admin_app import Browser, User, app_options
from karu import db
from karu.schedule import Schedule

from karu_admin import AdminPackage, anyone
from karu_admin.rules import no_one

PAGE = "/admin/schedule"
START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
ran: list[str] = []


@pytest.fixture(autouse=True)
def _clear() -> None:
    ran.clear()


def _broken() -> None:
    raise ValueError("no backup, password=hunter2")


def _tasks(s: Schedule) -> None:
    s.call(ran.append, "tidy").hourly().name("tidy up/daily").description("Removes old files")
    s.call(_broken).hourly().name("backup")
    s.call(ran.append, "report").hourly().weekdays().name("report")


@asynccontextmanager
async def _open(
    tasks: Any = _tasks, can_operate: Any = anyone, url: str = "sqlite+aiosqlite:///:memory:"
) -> AsyncGenerator[Browser]:
    options = app_options(AdminPackage(can_enter=anyone, can_operate=can_operate), DB_URL=url)
    options = dataclasses.replace(options, schedule=tasks)
    async with Browser(options) as client:
        # Dedicated DB per test; see test_running_a_task_by_hand_works_inside_refresh_database
        # for RefreshDatabase coverage.
        await client.app.migrator().run()
        async with client.app.scope(), db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
        client.freeze_time(START)
        client.acting_as(ada)
        with client.without_csrf():
            yield client


def _run_address(client: Browser, number: int) -> str:
    key = client.app.schedule.key_of(client.app.schedule.tasks[number])
    return f"{PAGE}/{hashlib.sha256(key.encode()).hexdigest()}/run"


async def test_the_last_runs_are_shown(database: str) -> None:
    async with _open(url=database) as client:
        (await client.get("/admin")).assert_see(f'href="{PAGE}"')
        page = (await client.get(PAGE)).assert_ok().assert_see_text("3 scheduled tasks")
        page.assert_see("tidy up/daily").assert_see("Removes old files").assert_see("No run yet")
        page.assert_dont_see("Late")

        await client.app.schedule.run_due_report(client.app)
        page = (await client.get(PAGE)).assert_see("Done").assert_see("Failed")
        page.assert_see("ValueError: no backup").assert_dont_see("hunter2")
        page.assert_dont_see("No run yet").assert_dont_see("Last worked").assert_dont_see("Late")

        client.travel(timedelta(hours=1, minutes=4))
        (await client.get(PAGE)).assert_dont_see("Late")
        client.travel(timedelta(minutes=2))
        page = (await client.get(PAGE)).assert_see_text("Is schedule:work running?")
        assert page.text.count('<div class="wrong">Late</div>') == 2  # not the one with a filter


async def test_a_failure_keeps_when_the_task_last_worked() -> None:
    works = [True, False]

    def sometimes() -> None:
        if not works.pop(0):
            raise RuntimeError("gone")

    async with _open(lambda s: s.call(sometimes).hourly()) as client:
        await client.app.schedule.run_due_report(client.app)
        client.travel(timedelta(hours=1))
        await client.app.schedule.run_due_report(client.app)
        (await client.get(PAGE)).assert_see("RuntimeError: gone").assert_see("Last worked")


async def test_a_long_task_is_not_late_but_one_whose_process_died_is() -> None:
    entered, leave = asyncio.Event(), asyncio.Event()

    async def slow() -> None:
        entered.set()
        await leave.wait()

    async with _open(lambda s: s.call(slow).every_five_minutes().without_overlapping()) as client:
        running = asyncio.create_task(client.app.schedule.run_due_report(client.app))
        await entered.wait()
        for _again in range(3):
            client.travel(timedelta(minutes=5))
            await client.app.schedule.run_due_report(client.app)
        (await client.get(PAGE)).assert_see("Running since").assert_dont_see("Late")
        client.travel(timedelta(minutes=11))  # nobody looked at the schedule since
        (await client.get(PAGE)).assert_see("Running since").assert_see("Late")
        # A press doesn't bring the scheduler back.
        (await client.post(_run_address(client, 0))).assert_redirect(PAGE)
        assert await client.app.wait_background()
        (await client.get(PAGE)).assert_see("Running since").assert_see("Late")
        leave.set()
        assert (await running).ok
        (await client.get(PAGE)).assert_see("Done").assert_dont_see("Late")


async def test_running_a_late_task_by_hand_does_not_say_that_the_scheduler_is_back() -> None:
    async with _open() as client:
        await client.app.schedule.run_due_report(client.app)
        client.travel(timedelta(hours=2))
        (await client.post(_run_address(client, 0))).assert_redirect(PAGE)
        assert await client.app.wait_background()
        assert ran == ["tidy", "report", "tidy"]
        page = await client.get(PAGE)
        assert page.text.count('<div class="wrong">Late</div>') == 2


async def test_a_run_that_ends_just_before_the_next_does_not_hide_a_missed_one() -> None:
    async with _open() as client:

        def slow() -> None:
            client.travel(timedelta(minutes=59, seconds=40))

        client.app.schedule.call(slow).hourly()
        await client.app.schedule.run_due_report(client.app)
        client.travel(timedelta(minutes=5, seconds=30))
        (await client.get(PAGE)).assert_see("Late")


async def test_a_clock_that_was_ahead_does_not_stop_the_records() -> None:
    fails = [False, True]

    def sometimes() -> None:
        if fails.pop(0):
            raise RuntimeError("the later run")

    async with _open(lambda s: s.call(sometimes).hourly()) as client:
        client.travel(timedelta(days=1))
        await client.app.schedule.run_due_report(client.app)
        client.travel(timedelta(days=-1, hours=1))
        await client.app.schedule.run_due_report(client.app)
        (await client.get(PAGE)).assert_see("Failed").assert_see("the later run")


async def test_an_older_run_does_not_replace_a_newer_one() -> None:
    entered, leave = asyncio.Event(), asyncio.Event()

    async def first_slow() -> None:
        if not entered.is_set():
            entered.set()
            await leave.wait()
            raise RuntimeError("the older run")

    async with _open(lambda s: s.call(first_slow).every_minute()) as client:
        older = asyncio.create_task(client.app.schedule.run_due_report(client.app))
        await entered.wait()
        client.travel(timedelta(minutes=1))
        assert (await client.app.schedule.run_due_report(client.app)).ok
        leave.set()
        assert not (await older).ok
        (await client.get(PAGE)).assert_see("Done").assert_dont_see("the older run")


async def test_an_error_with_odd_characters_is_stored(database: str) -> None:
    def broken() -> None:
        raise ValueError("bad \0 row \ud800")

    async with _open(lambda s: s.call(broken).hourly(), url=database) as client:
        await client.app.schedule.run_due_report(client.app)
        (await client.get(PAGE)).assert_see("ValueError: bad ? row ?")


async def test_a_task_with_a_date_that_never_comes() -> None:
    async with _open(lambda s: s.call(ran.append, "x").cron("0 0 30 2 *")) as client:
        assert (await client.post(_run_address(client, 0))).assert_redirect(PAGE)
        assert await client.app.wait_background()
        (await client.get(PAGE)).assert_ok().assert_see("Never").assert_see("Done")


async def test_a_task_runs_now_once() -> None:
    async with _open() as client:
        address = _run_address(client, 0)
        (await client.get(PAGE)).assert_see(f'action="{address}"')
        client.travel(timedelta(minutes=30))
        (await client.post(address)).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see_text("The task has started.")
        (await client.post(address)).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see_text("Someone just started this task.")
        assert await client.app.wait_background()
        assert ran == ["tidy"]
        (await client.get(PAGE)).assert_see("Done")
        (await client.post(f"{PAGE}/other/run")).assert_not_found()


async def test_what_is_wrong_with_the_schedule_is_said() -> None:
    def tasks(s: Schedule) -> None:
        s.command("no:such", "--token=t0ps3cret").daily()
        s.call(ran.append, "a").daily().name("same")
        s.call(ran.append, "b").daily().name("same")

    async with _open(tasks) as client:
        page = (await client.get(PAGE)).assert_ok().assert_see_text("no:such")
        page.assert_dont_see("t0ps3cret").assert_dont_see(_run_address(client, 1))
        (await client.post(_run_address(client, 1))).assert_not_found()


async def test_only_operators_see_the_schedule() -> None:
    async with _open(can_operate=no_one) as client:
        (await client.get("/admin")).assert_ok().assert_dont_see(f'href="{PAGE}"')
        (await client.get(PAGE)).assert_forbidden()
        (await client.post(_run_address(client, 1))).assert_forbidden()


async def test_running_a_task_by_hand_works_inside_refresh_database() -> None:
    options = app_options(
        AdminPackage(can_enter=anyone, can_operate=anyone),
        DB_URL="sqlite+aiosqlite:///:memory:",
    )
    options = dataclasses.replace(options, schedule=_tasks)
    async with Browser(options) as client:
        async with client.refresh_database():
            async with db.session() as session:
                session.add(ada := User(name="Ada", email="ada@example.com", password="x"))
            client.freeze_time(START)
            client.acting_as(ada)
            with client.without_csrf():
                async with asyncio.timeout(10):
                    (await client.post(_run_address(client, 0))).assert_redirect(PAGE)
                    assert await client.wait_background(timeout=5.0)
                    assert ran == ["tidy"]
                    (await client.get(PAGE)).assert_ok().assert_see("Done")
        assert await client.app.db.table("admin_task_runs").count() == 0
