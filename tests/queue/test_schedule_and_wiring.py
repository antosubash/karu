"""Tests for Phase 5a Slice 5a-3: karu.schedule, App/CLI/TestClient wiring, and queued events."""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from karu import App, Options, Registrar, Routes, StartupError
from karu._internal.clock import FrozenClock
from karu._internal.scope import require_app
from karu.config import read_testing_env
from karu.console.builtin import default_commands, standalone_commands
from karu.lottery import odds
from karu.queue import (
    JobEnvelope,
    JobFailed,
    UnknownJobError,
    Worker,
    job,
)
from karu.routing import Router
from karu.schedule import (
    Schedule,
    ScheduledTaskFailed,
    ScheduledTaskFinished,
    ScheduledTaskStarting,
)
from karu.task import Tick
from karu.testing import CommandTester, TestClient, run_lifespan
from karu.web import json_response


@dataclass(frozen=True, slots=True)
class _OrderPlaced:
    order_id: int
    customer: str


@job(name="tests.send_receipt")
@dataclass(slots=True)
class _SendReceiptJob:
    order_id: int

    async def handle(self) -> None:
        return None


@job(name="tests.dup_job")
@dataclass(slots=True)
class _DupJobA:
    async def handle(self) -> None:
        return None


@job(name="tests.dup_job")
@dataclass(slots=True)
class _DupJobB:
    async def handle(self) -> None:
        return None


async def test_scheduled_task_intervals_and_filters_with_frozen_clock() -> None:
    # 2026-03-02 is a Monday, 2026-03-01 is a Sunday
    clock = FrozenClock(datetime(2026, 3, 2, 9, 15, 0, tzinfo=UTC))
    sched = Schedule()

    t_5m = sched.call(lambda: None).every_five_minutes().name("5m")
    t_10m = sched.call(lambda: None).every_ten_minutes().name("10m")
    t_15m = sched.call(lambda: None).every_fifteen_minutes().name("15m")
    t_30m = sched.call(lambda: None).every_thirty_minutes().name("30m")
    t_hourly = sched.call(lambda: None).hourly().name("hourly")
    t_hourly_at = sched.call(lambda: None).hourly_at(15).name("hourly_at")
    t_daily_at = sched.call(lambda: None).daily_at("09:15").name("daily_at")
    t_weekly_on = sched.call(lambda: None).weekly_on("mon", "09:15").name("weekly_on")
    t_monthly = sched.call(lambda: None).monthly().name("monthly")
    t_weekdays = sched.call(lambda: None).every_minute().weekdays().name("weekdays")
    t_weekends = sched.call(lambda: None).every_minute().weekends().name("weekends")
    t_between = sched.call(lambda: None).every_minute().between("09:00", "10:00").name("between")
    t_overnight = sched.call(lambda: None).every_minute().between("22:00", "06:00").name("night")
    t_when = sched.call(lambda: None).every_minute().when(lambda dt: dt.minute == 15).name("when")
    t_skip = sched.call(lambda: None).every_minute().skip(lambda: True).name("skip")

    now = clock.now()
    assert await t_5m.is_due(now)
    assert not await t_10m.is_due(now)
    assert await t_15m.is_due(now)
    assert not await t_30m.is_due(now)
    assert not await t_hourly.is_due(now)
    assert await t_hourly_at.is_due(now)
    assert await t_daily_at.is_due(now)
    assert await t_weekly_on.is_due(now)
    assert not await t_monthly.is_due(now)
    assert await t_weekdays.is_due(now)
    assert not await t_weekends.is_due(now)
    assert await t_between.is_due(now)
    assert not await t_overnight.is_due(now)
    assert await t_when.is_due(now)
    assert not await t_skip.is_due(now)

    # First of month on Sunday at 00:00 -> monthly, weekends, overnight match
    sunday_midnight = datetime(2026, 3, 1, 0, 0, 0, tzinfo=UTC)
    assert await t_monthly.is_due(sunday_midnight)
    assert await t_weekends.is_due(sunday_midnight)
    assert not await t_weekdays.is_due(sunday_midnight)
    assert await t_overnight.is_due(sunday_midnight)
    assert await t_30m.is_due(sunday_midnight)
    assert await t_hourly.is_due(sunday_midnight)
    assert t_between.next_due(now) == datetime(2026, 3, 2, 9, 16, 0, tzinfo=UTC)

    # Validation checks
    with pytest.raises(ValueError, match="Invalid cron"):
        sched.call(lambda: None).cron("not-a-cron")
    for bad_ttl in (0.0, -5.0, math.nan, math.inf, True):
        with pytest.raises(ValueError, match="positive and finite"):
            sched.call(lambda: None).without_overlapping(expires_after=bad_ttl)  # type: ignore[arg-type]


async def test_schedule_without_overlapping_and_error_isolation() -> None:
    calls: list[str] = []
    entered = asyncio.Event()
    proceed = asyncio.Event()
    lifecycle: list[str] = []

    def configure_schedule(sched: Schedule) -> None:
        async def slow_task() -> None:
            calls.append("slow-start")
            entered.set()
            await proceed.wait()
            calls.append("slow-end")

        async def failing_task() -> None:
            calls.append("fail")
            raise RuntimeError("boom")

        async def trailing_task() -> None:
            calls.append("trailing")

        sched.call(slow_task).every_minute().without_overlapping(60.0).name("slow")
        sched.call(failing_task).every_minute().without_overlapping(60.0).name("failing")
        sched.call(trailing_task).every_minute().name("trailing")

    app = App(Options(env=read_testing_env(), schedule=configure_schedule))
    app.events.listen(
        ScheduledTaskStarting, lambda ev: lifecycle.append(f"start:{ev.task.display_name()}")
    )
    app.events.listen(
        ScheduledTaskFinished, lambda ev: lifecycle.append(f"done:{ev.task.display_name()}")
    )
    app.events.listen(
        ScheduledTaskFailed, lambda ev: lifecycle.append(f"fail:{ev.task.display_name()}")
    )

    now = datetime(2026, 3, 2, 10, 0, 0, tzinfo=UTC)
    app.set_clock(FrozenClock(now))

    async with app:
        first_run = asyncio.create_task(app.schedule.run_due(app, now=now))
        await entered.wait()
        # Concurrent run must skip "slow" cleanly while still running failing + trailing
        second_ran = await app.schedule.run_due(app, now=now)
        assert "slow" not in second_ran
        assert "trailing" in second_ran

        proceed.set()
        first_ran = await first_run
        assert "slow" in first_ran
        assert "failing" not in first_ran
        assert "trailing" in first_ran

        # Lock on both "slow" and "failing" must be released cleanly after finish/failure
        third_ran = await app.schedule.run_due(app, now=now)
        assert "slow" in third_ran
        assert "trailing" in third_ran

    assert "fail:failing" in lifecycle
    assert "done:slow" in lifecycle
    assert "done:trailing" in lifecycle


async def test_schedule_commands_run_list_and_work_stop_cleanly() -> None:
    ran: list[str] = []

    def configure_schedule(sched: Schedule) -> None:
        sched.call(lambda: ran.append("tick")).every_minute().name("heartbeat").description(
            "Periodic heartbeat"
        )

    app = App(Options(env=read_testing_env(), schedule=configure_schedule))
    fixed = datetime(2026, 3, 2, 12, 0, 0, tzinfo=UTC)
    app.set_clock(FrozenClock(fixed))
    tester = CommandTester(app)

    async with app:
        list_res = await tester.run("schedule:list")
        assert list_res.exit_code == 0
        assert "heartbeat" in list_res.output
        assert "Periodic heartbeat" in list_res.output
        assert "2026-03-02T12:01:00+00:00" in list_res.output

        run_res = await tester.run("schedule:run")
        assert run_res.exit_code == 0
        assert ran == ["tick"]

        work_task = asyncio.create_task(tester.run("schedule:work", "--interval=0.02"))
        await asyncio.sleep(0.06)
        app.stop_event.set()
        work_res = await asyncio.wait_for(work_task, timeout=2.0)
        assert work_res.exit_code == 0
        assert "Scheduler stopped." in work_res.output
        assert len(ran) >= 2


def test_app_boot_validation_jobs_ticks_and_queue_driver() -> None:
    with pytest.raises(StartupError) as exc_info:
        App(
            Options(
                env=read_testing_env({"QUEUE_DRIVER": "redis"}),
                jobs=(_DupJobA, _DupJobB),
                ticks=(
                    Tick("dup-tick", 1.0, lambda: None),
                    Tick("dup-tick", 2.0, lambda: None),
                ),
            )
        )
    text = str(exc_info.value)
    assert "Duplicate job name" in text
    assert "Duplicate tick name" in text
    assert "QUEUE_DRIVER is 'redis'" in text

    with pytest.raises(StartupError, match="Unsupported QUEUE_DRIVER"):
        App(Options(env=read_testing_env({"QUEUE_DRIVER": "bogus"})))


async def test_queued_event_listener_end_to_end_and_unknown_fails_closed() -> None:
    handled: list[tuple[int, str, bool]] = []
    failed_events: list[JobFailed] = []

    async def on_order_placed(ev: _OrderPlaced) -> None:
        handled.append((ev.order_id, ev.customer, require_app("test") is app))

    app = App(Options(env=read_testing_env({"QUEUE_DRIVER": "memory"})))
    app.events.listen_queued(_OrderPlaced, on_order_placed, name="orders.on_placed", queue="events")
    app.events.listen(JobFailed, lambda ev: failed_events.append(ev))

    async with app:
        await app.events.dispatch(_OrderPlaced(order_id=42, customer="Ada"))
        assert handled == []
        assert await app.queue.use("memory").size("events") == 1

        worker = Worker(app.queue, queues=("events",), connection="memory", once=True)
        processed = await worker.run()
        assert processed == 1
        assert handled == [(42, "Ada", True)]

        # An unregistered queued listener never runs. It waited ten minutes for newer code already.
        evil_env = JobEnvelope(
            id="evil-1",
            job_name="karu.event.queued_listener",
            payload={"listener_name": "evil.unregistered", "event_data": {"x": 1}},
            queue="events",
            max_tries=1,
            unknown_since=1.0,
        )
        await app.queue.push_raw_envelope(evil_env, connection="memory")
        worker2 = Worker(app.queue, queues=("events",), connection="memory", once=True)
        assert await worker2.run() == 1
        assert len(failed_events) == 1
        assert isinstance(failed_events[0].err, UnknownJobError)
        assert len(await app.queue.use("memory").failed_jobs()) == 1


async def test_tick_runner_autostarts_and_stops_cleanly() -> None:
    hits: list[bool] = []
    ticked = asyncio.Event()

    async def pulse() -> None:
        hits.append(require_app("test") is app)
        ticked.set()

    app = App(
        Options(
            env=read_testing_env(),
            ticks=(Tick("pulse", 0.02, pulse),),
        )
    )
    async with run_lifespan(app):
        await asyncio.wait_for(ticked.wait(), timeout=2.0)
        assert hits and all(hits)
    assert app._tick_runner is None


async def test_test_client_fakes_lottery_and_package_registrar() -> None:
    class _DemoPkg:
        def register(self, r: Registrar) -> None:
            r.jobs(_SendReceiptJob)
            r.ticks(Tick("pkg-tick", 30.0, lambda: None))
            r.schedule(lambda s: s.job(_SendReceiptJob(order_id=1)).daily().name("daily-receipt"))

    def api(router: Router) -> None:
        async def place(request: Any) -> Any:

            await request.app.events.dispatch(_OrderPlaced(order_id=7, customer="Grace"))
            await request.app.queue.dispatch(_SendReceiptJob(order_id=7), queue="mail")
            won = odds(1, 10).choose()
            return json_response({"won": won})

        router.post("/place", place)

    opts = Options(
        env=read_testing_env({"QUEUE_DRIVER": "memory"}),
        packages=(_DemoPkg(),),
        routes=Routes(api=api),
    )
    async with TestClient(opts) as client:
        with (
            client.fake_events() as ev_fake,
            client.fake_queue() as q_fake,
            client.lottery([True, False]),
        ):
            res = await client.post("/api/place")
            res.assert_ok().assert_json({"won": True})
            assert odds(1, 10).choose() is False
            ev_fake.assert_dispatched(_OrderPlaced, lambda e: e.order_id == 7)
            q_fake.assert_pushed_on("mail", _SendReceiptJob)
        # Freeze + travel helper works on client clock
        before = client.freeze_time(datetime(2026, 3, 2, 12, 0, 0, tzinfo=UTC))
        assert client.travel(timedelta(minutes=5)) == before + timedelta(minutes=5)
        assert any(t.display_name() == "daily-receipt" for t in client.app.schedule.events())


def test_package_registrar_custom_queue_connection_and_lazy_croniter() -> None:
    import sys

    from karu.queue.drivers_local import DiscardDriver

    class _CustomQueuePkg:
        def register(self, r: Registrar) -> None:
            r.queue_connection("audit", DiscardDriver())

    app = App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "audit"}),
            packages=(_CustomQueuePkg(),),
        )
    )
    assert app.queue.default_connection == "audit"
    assert isinstance(app.queue.use(), DiscardDriver)
    assert "karu.schedule" in sys.modules


def test_builtin_command_registration_boundaries() -> None:
    standalone_names = {cmd.name for cmd in standalone_commands()}
    assert standalone_names == {
        "agents:update",
        "docs:read",
        "docs:search",
        "help",
        "info",
        "key:generate",
        "list",
        "new",
    }

    default_names = {cmd.name for cmd in default_commands()}
    for expected in (
        "event:list",
        "queue:work",
        "queue:failed",
        "queue:retry",
        "queue:forget",
        "queue:flush",
        "queue:clear",
        "make:job",
        "schedule:run",
        "schedule:work",
        "schedule:list",
    ):
        assert expected in default_names
