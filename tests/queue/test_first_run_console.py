"""What the scheduler, worker and workflow commands tell someone running a new app."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from console_helpers import console_ctx

from karu import App, Options
from karu.config import read_testing_env
from karu.queue import FailedJob, job
from karu.queue._failed_fmt import format_failed_records
from karu.queue.commands import QueueFailedCommand, QueueShowCommand, QueueWorkCommand
from karu.schedule import Schedule
from karu.schedule.commands import ScheduleListCommand, ScheduleRunCommand, ScheduleWorkCommand
from karu.workflow import Workflow
from karu.workflow.commands import WorkflowListCommand

NOW = datetime(2026, 3, 2, 9, 15, tzinfo=UTC)


class Hello:
    name = "hello"
    description = "Say hello."

    async def handle(self, c: Any) -> int:
        return 0


@job(name="console.explode")
async def explode() -> None:
    raise RuntimeError("a long message " + "x" * 200 + " END")


class Unregistered:
    async def handle(self) -> None:
        return None


def _app(schedule: Any = None, **options: Any) -> App:
    return App(
        Options(
            env=read_testing_env({"QUEUE_DRIVER": "memory"}),
            schedule=schedule,
            jobs=(explode,),
            commands=(Hello(),),
            **options,
        )
    )


async def _run(app: App, command: Any, *args: str, width: int = 120) -> tuple[int, str]:
    ctx, out = console_ctx(app, args, command=command, width=width)
    return await command.handle(ctx), out.getvalue()


def _typo(s: Schedule) -> None:
    s.command("helo").daily()
    s.job(Unregistered).daily()
    s.command("hello").daily()
    s.job(explode).daily()


@pytest.mark.parametrize("command", [ScheduleWorkCommand(), ScheduleListCommand()])
async def test_a_schedule_with_an_unknown_target_is_refused(command: Any) -> None:
    app = _app(_typo)
    async with app:
        code, out = await _run(app, command)
    assert code == 1
    assert "helo" in out and "Unregistered" in out
    assert "console.explode" not in out.split("unknown")[-1]


async def test_schedule_run_warns_and_still_runs_the_rest() -> None:
    def schedule(s: Schedule) -> None:
        s.command("helo").when(lambda: False)
        s.command("hello").every_minute()

    app = _app(schedule)
    async with app:
        code, out = await _run(app, ScheduleRunCommand())
    assert code == 0
    assert "helo" in out and "Running [command:hello]" in out


async def test_a_printed_run_is_not_logged_again(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(lambda s: s.command("hello").every_minute())
    logged: list[str] = []
    async with app:
        monkeypatch.setattr(
            app, "logger", type("L", (), {"info": lambda _s, event, **k: logged.append(event)})()
        )
        await _run(app, ScheduleRunCommand())
        assert logged == []
        await app.schedule.run_due(app, now=NOW)
    assert logged == ["schedule.task.starting", "schedule.task.finished"]


async def test_the_worker_says_what_it_listens_to() -> None:
    app = _app()
    async with app:
        _, out = await _run(app, QueueWorkCommand(), "--stop-when-empty", "--queue=mail,default")
    assert "mail, default" in out and "memory" in out


async def test_a_failed_job_can_be_read_in_full() -> None:
    app = _app()
    async with app:
        driver = app.queue.use("memory")
        await app.queue.dispatch(explode(), after_commit=False)
        receipt, popped = await driver.pop(("default",))
        await driver.fail(receipt, popped, _raised(), connection="memory")
        rows = await driver.failed_jobs()
        uuid = rows[0]["uuid"]
        _, listed = await _run(app, QueueFailedCommand(), width=200)
        _, as_json = await _run(app, QueueFailedCommand(), "--json")
        code, shown = await _run(app, QueueShowCommand(), uuid, width=60)
        missing, message = await _run(app, QueueShowCommand(), "nope")
    assert "queue:show" in listed
    assert "END" in as_json
    assert code == 0 and "Traceback (most recent call last)" in shown and "END" in shown
    assert "console.explode" in shown
    assert missing == 1 and "not found" in message


def _raised() -> BaseException:
    try:
        raise RuntimeError("a long message " + "x" * 200 + " END")
    except RuntimeError as exc:
        return exc


class Noop(Workflow):
    async def run(self, ctx: Any, payload: dict[str, Any]) -> None:
        return None


async def test_workflow_ids_are_never_cut() -> None:
    app = _app(workflows=(Noop,))
    async with app:
        run_id = await app.workflows.start(Noop)
        _, out = await _run(app, WorkflowListCommand(), width=40)
    assert run_id in out


@pytest.mark.parametrize(("driver", "warned"), [("sync", True), ("memory", False)])
async def test_workflows_on_the_sync_queue_warn_at_boot(
    driver: str, warned: bool, caplog: pytest.LogCaptureFixture
) -> None:
    from karu._boot_checks import warn_risky_settings

    events: list[tuple[str, str]] = []

    class _Sink:
        def warning(self, event: str, **kwargs: Any) -> None:
            events.append((event, str(kwargs.get("detail", ""))))

    env = read_testing_env({"QUEUE_DRIVER": driver, "APP_ENV": "local", "APP_DEBUG": "true"})
    app = App(Options(env=env, workflows=(Noop,)))
    assert "can't sleep" not in caplog.text
    app.logger = _Sink()
    warn_risky_settings(app)
    assert any(ev == "workflow.sync_queue" and "can't sleep" in msg for ev, msg in events) is warned
    await app.close()


def test_a_failed_job_is_summed_up_by_its_error_without_terminal_codes() -> None:
    raw = (
        'Traceback (most recent call last):\n  File "x.py", line 1, in f\n    f()\n'
        "ValueError: first \x1b[2Jline\nsecond line\n  detail\n"
    )
    (row,) = format_failed_records([FailedJob.from_record({"uuid": "u", "exception": raw})])
    assert row["exception"] == "ValueError: first [2Jline"
