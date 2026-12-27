"""Round 5 DX regressions: scheduler outcomes, timezones, worker/scheduler logs, karu.dates tz."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

import pytest

from karu import App, Options
from karu.config import Env
from karu.errors import StartupError
from karu.queue import job
from karu.schedule import Schedule, ScheduledTaskSkipped
from karu.testing import TestClient


class _SpyLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, str, dict[str, Any]]] = []

    def __getattr__(self, level: str) -> Any:
        def _log(event: str, **kw: Any) -> None:
            self.records.append((level, event, kw))

        return _log

    def events(self, level: str | None = None) -> list[str]:
        return [ev for lvl, ev, _ in self.records if level is None or lvl == level]


_calls: list[str] = []


def _boom() -> None:
    _calls.append("boom")
    raise RuntimeError("smtp down")


def _fine() -> None:
    _calls.append("fine")


# --- clinic#4: failed tasks are reported and exit non-zero ------------------------------


async def test_schedule_run_reports_failed_task_and_exits_non_zero() -> None:
    def sched(s: Schedule) -> None:
        s.call(_boom).every_minute().name("boom")
        s.call(_fine).every_minute().name("fine")

    _calls.clear()
    async with TestClient(Options(schedule=sched)) as c:
        result = await c.command().run("schedule:run")
    assert _calls == ["boom", "fine"]
    assert "No scheduled commands are ready to run" not in result.output
    assert "Running [boom] ... FAIL" in result.output
    assert "RuntimeError: smtp down" in result.output
    assert "Running [fine] ... DONE" in result.output
    assert result.exit_code == 1


async def test_schedule_run_report_api_and_run_due_compat() -> None:
    def sched(s: Schedule) -> None:
        s.call(_boom).every_minute().name("boom")
        s.call(_fine).every_minute().name("fine")

    async with TestClient(Options(schedule=sched)) as c:
        report = await c.app.schedule.run_due_report(c.app)
        assert (report.ran, report.failed, report.skipped, report.ok) == (
            ["fine"],
            ["boom"],
            [],
            False,
        )
        assert await c.app.schedule.run_due(c.app) == ["fine"]


async def test_schedule_run_with_nothing_due_still_says_so() -> None:
    def sched(s: Schedule) -> None:
        s.call(_fine).cron("0 0 1 1 *").name("yearly")

    async with TestClient(Options(schedule=sched)) as c:
        c.freeze_time(datetime(2026, 6, 1, 12, 0, tzinfo=UTC))
        result = await c.command().run("schedule:run")
    assert "No scheduled commands are ready to run." in result.output
    assert result.exit_code == 0


# --- feedwatch#13: on_one_server skip vs not due ----------------------------------------


async def test_on_one_server_skip_is_reported_distinctly() -> None:
    def sched(s: Schedule) -> None:
        s.call(_fine).every_minute().name("poll").on_one_server()

    moment = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    async with TestClient(Options(schedule=sched)) as c:
        app = c.app  # a second node sharing the cache behaves the same as a second pass here
        skipped: list[Any] = []
        app.events.listen(ScheduledTaskSkipped, skipped.append)
        assert await app.schedule.run_due(app, now=moment) == ["poll"]
        report = await app.schedule.run_due_report(app, now=moment)
    assert report.ran == [] and report.skipped == ["poll"]
    assert "another server" in report.outcomes[0].reason
    assert [ev.task.display_name() for ev in skipped] == ["poll"]


async def test_schedule_run_prints_skip_reason_and_list_shows_one_server() -> None:
    def sched(s: Schedule) -> None:
        s.call(_fine).every_minute().name("poll").on_one_server()
        s.call(_fine).hourly().name("guarded").without_overlapping()

    async with TestClient(Options(schedule=sched)) as c:
        moment = c.freeze_time(datetime(2026, 6, 1, 12, 0, tzinfo=UTC))
        await c.app.cache.add(
            "schedule:once:"
            + __import__("hashlib").sha256(b"poll").hexdigest()
            + ":"
            + moment.strftime("%Y%m%d%H%M"),
            True,
            ttl=60,
        )
        run = await c.command().run("schedule:run")
        listed = await c.command().run("schedule:list", "--json")
    assert "Skipping [poll]: already ran on another server" in run.output
    assert "No scheduled commands are ready to run" not in run.output
    assert run.exit_code == 0
    by_name = {item["name"]: item for item in json.loads(listed.output)}
    assert by_name["poll"]["overlap"] == "one-server"
    assert by_name["poll"]["on_one_server"] is True
    assert by_name["poll"]["without_overlapping"] is False
    assert by_name["guarded"]["overlap"] == "no-overlap"


# --- clinic#6: timezones -----------------------------------------------------------------


async def test_scheduled_task_timezone_controls_cron_matching() -> None:
    sched = Schedule()
    london = sched.call(_fine).daily_at("18:00").timezone("Europe/London")
    utc = sched.call(_fine).daily_at("18:00")
    summer_17_utc = datetime(2026, 7, 1, 17, 0, tzinfo=UTC)  # 18:00 BST
    assert await london.is_due(summer_17_utc)
    assert not await utc.is_due(summer_17_utc)
    due = london.next_due(summer_17_utc)
    assert due is not None
    assert due.isoformat() == "2026-07-02T18:00:00+01:00"
    with pytest.raises(ValueError, match="Unknown timezone"):
        sched.call(_fine).timezone("Mars/Olympus")


async def test_schedule_defaults_to_app_timezone() -> None:
    import dataclasses

    def sched(s: Schedule) -> None:
        s.call(_fine).daily_at("08:00").name("morning")

    env = Env({})
    async with TestClient(
        Options(
            env=env,
            configure=lambda cfg, _: dataclasses.replace(
                cfg, app=dataclasses.replace(cfg.app, timezone="Asia/Kolkata")
            ),
            schedule=sched,
        )
    ) as c:
        [task] = c.app.schedule.events()
        assert await task.is_due(datetime(2026, 1, 5, 2, 30, tzinfo=UTC))  # 08:00 IST
        listed = json.loads((await c.command().run("schedule:list", "--json")).output)
    assert listed[0]["timezone"] == "Asia/Kolkata"
    assert listed[0]["next_due"].endswith("+05:30")


def test_invalid_app_timezone_fails_at_boot() -> None:
    import dataclasses

    with pytest.raises(StartupError, match="APP_TIMEZONE"):
        App(
            Options(
                env=Env({}),
                configure=lambda cfg, _: dataclasses.replace(
                    cfg, app=dataclasses.replace(cfg.app, timezone="Not/AZone")
                ),
            )
        )


async def test_karu_date_today_and_local_use_app_timezone() -> None:
    import dataclasses

    from karu import dates as kdate

    env = Env({})
    async with TestClient(
        Options(
            env=env,
            configure=lambda cfg, _: dataclasses.replace(
                cfg, app=dataclasses.replace(cfg.app, timezone="America/New_York")
            ),
        )
    ) as c:
        c.freeze_time(datetime(2026, 1, 6, 2, 0, tzinfo=UTC))  # 21:00 Jan 5 in New York
        async with c.scope():
            assert kdate.now() == datetime(2026, 1, 6, 2, 0, tzinfo=UTC)  # storage stays UTC
            assert kdate.today() == date(2026, 1, 5)
            assert kdate.today("UTC") == date(2026, 1, 6)
            assert kdate.local().hour == 21
            assert kdate.is_today(date(2026, 1, 5))
            assert kdate.start_of_day() == datetime(2026, 1, 5, 5, 0, tzinfo=UTC)
            assert kdate.end_of_day(date(2026, 1, 5)).astimezone(UTC).hour == 4
            assert str(kdate.app_timezone()) == "America/New_York"
    assert kdate.today("UTC") == datetime.now(UTC).date()  # no scope: UTC


# --- feedwatch#6: worker / scheduler success logs --------------------------------------


@job(queue="default")
class _OkJob:
    async def handle(self) -> None:
        return None


async def test_queue_work_logs_processing_and_processed_with_duration() -> None:
    env = Env({"QUEUE_DRIVER": "memory"})
    async with TestClient(Options(env=env, jobs=[_OkJob])) as c:
        spy = _SpyLogger()
        c.app.logger = spy
        await c.app.queue.dispatch(_OkJob())
        await c.command().run("queue:work", "--stop-when-empty")
        assert spy.events("info") == ["queue.job.processing", "queue.job.processed"]
        _, _, fields = spy.records[-1]
        assert fields["job"].endswith("_OkJob") and fields["job_id"]
        assert isinstance(fields["duration_ms"], float)

        spy.records.clear()
        await c.app.queue.dispatch(_OkJob())
        await c.command().run("queue:work", "--stop-when-empty", "--quiet")
        assert spy.events("info") == []


async def test_scheduler_logs_task_outcomes() -> None:
    def sched(s: Schedule) -> None:
        s.call(_fine).every_minute().name("fine")
        s.call(_boom).every_minute().name("boom")

    async with TestClient(Options(schedule=sched)) as c:
        spy = _SpyLogger()
        c.app.logger = spy
        await c.app.schedule.run_due_report(c.app)
    assert "schedule.task.finished" in spy.events("info")
    assert "schedule.task.failed" in spy.events("warning")
    finished = next(kw for _, ev, kw in spy.records if ev == "schedule.task.finished")
    assert finished["task"] == "fine" and isinstance(finished["duration_ms"], float)
