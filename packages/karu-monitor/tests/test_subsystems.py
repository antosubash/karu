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
        assert schedules[0].summary == "reports:daily"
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
