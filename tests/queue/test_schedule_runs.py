"""The scheduler keeps going: slow runs, failing filters, duplicate tasks and commands."""

from __future__ import annotations

import asyncio
import os
import signal
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from karu import App, Options, require_app
from karu._internal.signals import stop_on_signals
from karu.config import read_testing_env
from karu.schedule import Schedule, ScheduledTaskFinished, ScheduledTaskStarting
from karu.schedule.commands import _run_every_minute
from karu.testing import CommandTester

NOW = datetime(2026, 3, 2, 9, 15, tzinfo=UTC)
ran: list[Any] = []


@pytest.fixture(autouse=True)
def _clear() -> None:
    ran.clear()


def _app(configure: Any, **options: Any) -> App:
    return App(Options(env=read_testing_env(), schedule=configure, **options))


async def test_filters_may_be_async() -> None:
    async def no() -> bool:
        return False

    async def yes(now: datetime) -> bool:
        return now.minute == 15

    schedule = Schedule()
    assert not await schedule.call(print).every_minute().when(no).is_due(NOW)
    assert await schedule.call(print).every_minute().when(yes).is_due(NOW)
    assert not await schedule.call(print).every_minute().skip(yes).is_due(NOW)
    assert await schedule.call(print).every_minute().skip(no).is_due(NOW)


async def test_a_failing_filter_or_listener_does_not_stop_the_other_tasks() -> None:
    def broken() -> bool:
        raise RuntimeError("filter broke")

    def configure(s: Schedule) -> None:
        s.call(ran.append, "never").every_minute().when(broken).name("broken")
        s.call(ran.append, "next").every_minute().name("next")

    def listener(_event: ScheduledTaskStarting) -> None:
        raise RuntimeError("listener broke")

    app = _app(configure, register=lambda r: r.listen(ScheduledTaskStarting, listener))
    async with app:
        report = await app.schedule.run_due_report(app, now=NOW)
    assert ran == ["next"]
    assert [(o.name, o.status) for o in report.outcomes] == [("broken", "failed"), ("next", "done")]


async def test_a_task_that_cancels_its_own_work_fails_without_stopping_the_others() -> None:
    async def cancelled() -> None:
        work = asyncio.ensure_future(asyncio.sleep(1))
        work.cancel()
        await work

    def configure(s: Schedule) -> None:
        s.call(cancelled).every_minute().name("cancelled")
        s.call(ran.append, "never").every_minute().when(cancelled).name("filter")
        s.call(ran.append, "next").every_minute().name("next")

    async def listener(_event: ScheduledTaskStarting) -> None:
        await cancelled()

    app = _app(configure, register=lambda r: r.listen(ScheduledTaskStarting, listener))
    async with app:
        report = await app.schedule.run_due_report(app, now=NOW)
    assert ran == ["next"]
    assert [o.status for o in report.outcomes] == ["failed", "failed", "done"]


async def test_one_function_scheduled_twice_has_two_guards() -> None:
    def configure(s: Schedule) -> None:
        for name in ("a", "b"):
            s.call(ran.append, name).every_minute().on_one_server().without_overlapping()

    app = _app(configure)
    async with app:
        await app.schedule.run_due(app, now=NOW)
        await app.schedule.run_due(app, now=NOW)  # another server, in the same minute
    assert ran == ["a", "b"]


async def test_a_scheduled_command_leaves_the_app_running() -> None:
    closed: list[str] = []

    class Hello:
        name = "hello"
        description = "Say hello."

        async def handle(self, c: Any) -> int:
            ran.append("hello")
            return 0

    app = _app(
        lambda s: s.command("hello").every_minute(),
        commands=(Hello(),),
        register=lambda r: r.on_shutdown(lambda: closed.append("closed")),
    )
    async with app:
        for _ in range(2):
            assert await app.schedule.run_due(app, now=NOW) == ["command:hello"]
        assert closed == []
        assert not app.stop_event.is_set()
    assert ran == ["hello", "hello"]


async def test_a_task_does_not_overlap_itself_after_its_lock_expired() -> None:
    release = asyncio.Event()

    async def slow() -> None:
        ran.append("slow")
        await release.wait()

    app = _app(lambda s: s.call(slow).every_minute().without_overlapping(0.01))
    async with app:
        first = asyncio.create_task(app.schedule.run_due(app, now=NOW))
        await asyncio.sleep(0.05)
        report = await app.schedule.run_due_report(app, now=NOW + timedelta(minutes=1))
        release.set()
        await first
    assert ran == ["slow"]
    assert [o.status for o in report.outcomes] == ["skipped"]


async def test_a_cancelled_run_keeps_the_lock_while_a_sync_task_runs_on() -> None:
    started, release = threading.Event(), threading.Event()

    def slow() -> None:
        ran.append("slow")
        started.set()
        release.wait(5)

    app = _app(lambda s: s.call(slow).every_minute().without_overlapping())
    async with app:
        first = asyncio.create_task(app.schedule.run_due(app, now=NOW))
        await asyncio.to_thread(started.wait, 5)
        first.cancel()
        await asyncio.wait([first])
        report = await app.schedule.run_due_report(app, now=NOW + timedelta(minutes=1))
        release.set()
    assert ran == ["slow"]
    assert [o.status for o in report.outcomes] == ["skipped"]


async def test_a_cancelled_coroutine_from_a_lambda_releases_the_lock() -> None:
    started = asyncio.Event()

    async def work() -> None:
        started.set()
        await asyncio.sleep(5)

    app = _app(lambda s: s.call(lambda: work()).every_minute().without_overlapping())
    async with app:
        for minute in range(2):
            now = NOW + timedelta(minutes=minute)
            run = asyncio.create_task(app.schedule.run_due(app, now=now))
            await asyncio.wait_for(started.wait(), 5)
            started.clear()
            run.cancel()
            await asyncio.wait([run])


async def test_a_sync_task_does_not_block_the_event_loop() -> None:
    finish = threading.Event()

    def blocking() -> None:
        ran.append(finish.wait(5.0))

    app = _app(lambda s: s.call(blocking).every_minute())
    async with app:
        running = asyncio.create_task(app.schedule.run_due(app, now=NOW))
        await asyncio.sleep(0.02)
        finish.set()
        await running
    assert ran == [True]


async def test_the_scheduler_follows_a_clock_that_is_set_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = NOW + timedelta(days=1, seconds=30)
    minutes: list[datetime] = []

    class Clock:
        def now(self) -> datetime:
            return current

    async def wait_for_stop(_stop: asyncio.Event, *, delay: float) -> bool:
        nonlocal current
        await asyncio.sleep(0)
        current += timedelta(seconds=delay)
        if len(minutes) == 1:
            current = NOW + timedelta(seconds=30)
        return len(minutes) >= 3

    async def run(minute: datetime) -> None:
        minutes.append(minute)

    monkeypatch.setattr("karu.schedule.commands.wait_for_stop", wait_for_stop)
    await _run_every_minute(Clock(), asyncio.Event(), run)
    assert minutes[-1] - NOW <= timedelta(minutes=2)


async def test_the_scheduler_runs_the_current_minute_after_a_sleep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = NOW + timedelta(seconds=30)
    minutes: list[datetime] = []

    class Clock:
        def now(self) -> datetime:
            return current

    async def wait_for_stop(_stop: asyncio.Event, *, delay: float) -> bool:
        nonlocal current
        await asyncio.sleep(0)
        current += timedelta(seconds=delay) if minutes else timedelta(hours=6)
        return len(minutes) >= 2

    async def run(minute: datetime) -> None:
        minutes.append(minute)

    monkeypatch.setattr("karu.schedule.commands.wait_for_stop", wait_for_stop)
    await _run_every_minute(Clock(), asyncio.Event(), run)
    assert minutes == [NOW + timedelta(hours=6), NOW + timedelta(hours=6, minutes=1)]


async def test_a_slow_run_neither_delays_nor_skips_the_next_minutes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = NOW + timedelta(seconds=30)
    stop = asyncio.Event()
    release = asyncio.Event()
    minutes: list[int] = []

    class Clock:
        def now(self) -> datetime:
            return current

    async def wait_for_stop(_stop: asyncio.Event, *, delay: float) -> bool:
        nonlocal current
        await asyncio.sleep(0)
        # Every second timer fires a moment early.
        early = 0.001 if len(minutes) % 2 else 0.0
        current += timedelta(seconds=delay - early)
        return len(minutes) >= 4

    async def run(minute: datetime) -> None:
        minutes.append(minute.minute)
        if len(minutes) == 1:
            await release.wait()
        if len(minutes) == 4:
            release.set()

    monkeypatch.setattr("karu.schedule.commands.wait_for_stop", wait_for_stop)
    async with asyncio.timeout(3.0):
        await _run_every_minute(Clock(), stop, run)
    assert minutes == [16, 17, 18, 19]


async def test_a_task_runs_now_although_it_is_not_due() -> None:
    def configure(s: Schedule) -> None:
        s.call(ran.append, 1).monthly().when(lambda: False).on_one_server()
        s.call(ran.append, 2).monthly()
        s.job(object).monthly().name("broken")

    started: list[str] = []
    app = _app(
        configure,
        register=lambda r: r.listen(
            ScheduledTaskStarting, lambda e: started.append(app.schedule.key_of(e.task))
        ),
    )
    async with app:
        first, second, broken = app.schedule.tasks
        for _again in range(2):
            assert (await app.schedule.run_task(app, first)).status == "done"
        assert (await app.schedule.run_task(app, second)).status == "done"
        outcome = await app.schedule.run_task(app, broken)
    assert (outcome.status, outcome.name) == ("failed", "broken")
    assert outcome.error is not None
    assert ran == [1, 1, 2]
    label = first.display_name()
    assert started == [label, label, f"{label}#2", "broken"]
    with pytest.raises(ValueError, match="isn't a task of this schedule"):
        Schedule().key_of(first)


async def test_a_task_that_runs_already_is_not_run_again_now() -> None:
    entered, leave = asyncio.Event(), asyncio.Event()

    async def slow() -> None:
        entered.set()
        await leave.wait()

    app = _app(lambda s: s.call(slow).every_minute().without_overlapping())
    async with app:
        (task,) = app.schedule.tasks
        running = asyncio.create_task(app.schedule.run_due_report(app, now=NOW))
        await entered.wait()
        assert (await app.schedule.run_task(app, task)).status == "skipped"
        leave.set()
        assert (await running).ok
        assert (await app.schedule.run_task(app, task)).status == "done"


async def test_listeners_can_use_the_app() -> None:
    def listener(_event: ScheduledTaskStarting) -> None:
        ran.append(require_app("the test"))

    app = _app(
        lambda s: s.call(int).every_minute(),
        register=lambda r: r.listen(ScheduledTaskStarting, listener),
    )
    async with app:
        await app.schedule.run_due(app, now=NOW)
    assert ran == [app]


async def test_a_task_that_runs_now_leaves_the_signals_to_the_web_server() -> None:
    async def work() -> None:
        with stop_on_signals(asyncio.Event()):  # as queue:work does
            os.kill(os.getpid(), signal.SIGTERM)

    before = signal.signal(signal.SIGTERM, lambda *_args: ran.append("server"))
    try:
        app = _app(lambda s: s.call(work).monthly())
        async with app:
            outcome = await app.schedule.run_task(app, app.schedule.tasks[0])
        os.kill(os.getpid(), signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, before)
    assert outcome.status == "done"
    assert ran == ["server", "server"]


async def test_the_events_of_a_run_name_its_start() -> None:
    def register(r: Any) -> None:
        r.listen(ScheduledTaskStarting, lambda e: ran.append((e.started_at, e.by_hand)))
        r.listen(ScheduledTaskFinished, lambda e: ran.append((e.started_at, e.by_hand)))

    app = _app(lambda s: s.call(int).every_minute(), register=register)
    async with app:
        await app.schedule.run_due(app, now=NOW)
        await app.schedule.run_task(app, app.schedule.tasks[0])
    first, first_end, second, second_end = ran
    assert first == first_end
    assert second == second_end
    assert [first[1], second[1]] == [False, True]


async def test_a_date_that_never_comes() -> None:
    app = _app(lambda s: s.call(print).cron("0 0 30 2 *").name("by hand"))
    async with app:
        assert app.schedule.tasks[0].next_due(NOW) is None
        result = await CommandTester(app).run("schedule:list")
        assert "never" in result.output
        result = await CommandTester(app).run("schedule:list", "--json")
        assert '"next_due":null' in result.output.replace(" ", "")


async def test_a_worker_in_a_command_of_the_app_still_stops_on_a_signal() -> None:
    stop = asyncio.Event()

    async def work() -> None:
        with stop_on_signals(stop):
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.wait_for(stop.wait(), timeout=2)

    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL
    app = _app(lambda s: s.call(work).monthly())
    async with app:
        assert (await app.schedule.run_task(app, app.schedule.tasks[0])).status == "done"
