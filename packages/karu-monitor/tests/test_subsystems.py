"""Tests for Phase 3 subsystem watchers (jobs, schedule, workflows, auth, logs, models)."""

from __future__ import annotations

from dataclasses import dataclass

from karu import Options, Routes, event, log
from karu.auth import LoginFailed, LoginThrottled
from karu.dates import now
from karu.orm.events import Created
from karu.queue import JobEnvelope, JobProcessed, JobProcessing
from karu.routing import Router
from karu.schedule import ScheduledTask, ScheduledTaskFinished
from karu.testing import TestClient
from karu.web import Request, Response, text
from karu.workflow import RunCompleted, RunFailed

from karu_monitor import MONITOR_WATCH_MODELS, MonitorPackage
from karu_monitor.store import list_entries


@dataclass(slots=True)
class FakeOrder:
    id: int
    total: int


def _routes(router: Router) -> None:
    async def trigger_all(_request: Request) -> Response:
        log.warning("billing.retry_needed", invoice_id=7, api_secret="shh_secret")
        log.info("billing.info_ignored", invoice_id=7)
        log.warning("monitor.self_ignored")
        await event.dispatch(LoginFailed(email="typed-password-by-mistake@example.com"))
        await event.dispatch(LoginThrottled(email="user@example.com", retry_after=60.0))
        await event.dispatch(RunCompleted(run_id="r1", workflow_name="onboarding"))
        await event.dispatch(RunFailed(run_id="r2", workflow_name="billing", error="declined"))
        env = JobEnvelope(id="j1", job_name="app.jobs.SendInvoice", payload={}, queue="default")
        await event.dispatch(JobProcessing(envelope=env, job=None))
        await event.dispatch(JobProcessed(envelope=env, job=None))
        task = ScheduledTask("command", "reports:daily").daily()
        await event.dispatch(ScheduledTaskFinished(task=task, duration_ms=12.5, started_at=now()))
        await event.dispatch(Created(model=FakeOrder(id=99, total=500)))
        return text("ok")

    router.get("/trigger", trigger_all).name("trigger")


async def test_phase3_watchers_and_activity_ui() -> None:
    async with (
        TestClient(
            Options(
                routes=Routes(web=_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        (await client.get("/trigger")).assert_ok()

        async with client.app.scope():
            jobs = await list_entries("job")
            schedules = await list_entries("schedule")
            workflows = await list_entries("workflow")
            auths = await list_entries("auth")
            logs = await list_entries("log")
            models = await list_entries("model")

        assert len(jobs) == 1
        assert jobs[0].summary == "app.jobs.SendInvoice"
        assert len(schedules) == 1
        assert schedules[0].summary == "command:reports:daily"
        assert len(workflows) == 2
        assert len(auths) == 2
        # Never store typed login email in LoginFailed / LoginThrottled
        assert "typed-password-by-mistake" not in str([a.content for a in auths])
        assert len(logs) == 1
        assert "shh_secret" not in str(logs[0].content)
        # Model watcher is opt-in (off by default)
        assert len(models) == 0

        # Enable model watcher at runtime and trigger again
        async with client.app.scope():
            await client.app.settings.set(MONITOR_WATCH_MODELS, True)
            client.app.settings.flush_cache()
        (await client.get("/trigger")).assert_ok()
        async with client.app.scope():
            models_after = await list_entries("model")
        assert len(models_after) == 1
        assert models_after[0].summary == "FakeOrder.created #99"

        # Activity UI renders list, type filters, and detail view
        (await client.get("/monitor/activity")).assert_ok().assert_see_text("Activity Feed")
        (await client.get("/monitor/activity?type=job")).assert_ok().assert_see_text(
            "app.jobs.SendInvoice"
        )
        (await client.get(f"/monitor/activity/{jobs[0].id}")).assert_ok().assert_see_text(
            "Parent Request"
        )


async def test_schedule_expr_and_job_failure_dedup_and_nested_jobs() -> None:
    from karu.queue import JobFailed

    def custom_routes(router: Router) -> None:
        async def run_edge_cases(_request: Request) -> Response:
            # 1. ScheduledTask with custom name & cron expr
            task = ScheduledTask("command", "reports:daily").daily().name("daily-report")
            await event.dispatch(
                ScheduledTaskFinished(task=task, duration_ms=5.0, started_at=now())
            )
            # 2. Permanent job failure: JobProcessing -> JobFailed -> JobProcessed(err=...)
            fail_env = JobEnvelope(
                id="fail-1", job_name="app.jobs.BrokenJob", payload={}, queue="q"
            )
            err = RuntimeError("permanent boom")
            await event.dispatch(JobProcessing(envelope=fail_env, job=None))
            await event.dispatch(JobFailed(envelope=fail_env, err=err))
            await event.dispatch(JobProcessed(envelope=fail_env, job=None, err=err))
            # 3. Nested sync jobs: outer starts -> inner starts -> inner finishes -> outer finishes
            outer = JobEnvelope(id="outer-1", job_name="app.jobs.OuterJob", payload={}, queue="q")
            inner = JobEnvelope(id="inner-1", job_name="app.jobs.InnerJob", payload={}, queue="q")
            await event.dispatch(JobProcessing(envelope=outer, job=None))
            await event.dispatch(JobProcessing(envelope=inner, job=None))
            await event.dispatch(JobProcessed(envelope=inner, job=None))
            await event.dispatch(JobProcessed(envelope=outer, job=None))
            return text("ok")

        router.get("/edge", run_edge_cases).name("edge")

    async with (
        TestClient(
            Options(
                routes=Routes(web=custom_routes),
                packages=(MonitorPackage(),),
            ),
            env={"APP_ENV": "local"},
        ) as client,
        client.refresh_database(),
    ):
        (await client.get("/edge")).assert_ok()
        async with client.app.scope():
            schedules = await list_entries("schedule")
            jobs = await list_entries("job")

        assert len(schedules) == 1
        assert schedules[0].summary == "daily-report"
        assert schedules[0].content["expression"] == "0 0 * * *"

        # 3 jobs total (BrokenJob deduplicated to 1, plus OuterJob and InnerJob)
        assert len(jobs) == 3
        broken = [j for j in jobs if j.content.get("envelope_id") == "fail-1"]
        assert len(broken) == 1
        assert broken[0].duration_ms is not None
        outer_entry = next(j for j in jobs if j.content.get("envelope_id") == "outer-1")
        assert outer_entry.duration_ms is not None and outer_entry.duration_ms >= 0.0
