"""`queue:status`, the queue depth of every queue, and the limit of `queue:failed`."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any

import pytest

from karu import App, Options
from karu._internal.clock import FrozenClock
from karu.config import read_testing_env
from karu.dates import now
from karu.metrics import MetricsConfig
from karu.queue import MemoryDriver, QueueCounts, Worker, job
from karu.testing import CommandTester


@job(name="status.work")
async def work(fails: bool = False) -> None:
    if fails:
        raise RuntimeError("broken")


@job(name="status.once", tries=1)
async def fail_once(number: int) -> None:
    raise RuntimeError(f"broken {number}")


def _app(**more: Any) -> App:
    env = read_testing_env({"QUEUE_DRIVER": "memory"})
    return App(Options(env=env, jobs=[work, fail_once], metrics=MetricsConfig(), **more))


async def test_the_status_lists_every_queue() -> None:
    app = _app(queue_connections={"audit": MemoryDriver()})
    clock = FrozenClock(now())
    app.set_clock(clock)
    async with app:
        await app.queue.dispatch(work(), queue="mail")
        await app.queue.dispatch(work(), queue="mail")
        clock.travel(timedelta(seconds=90))
        await app.queue.dispatch(work(), queue="mail", delay=60)
        await app.queue.dispatch(work(), queue="logs", connection="audit")
        await app.queue.dispatch(fail_once(1))
        await Worker(app.queue, stop_when_empty=True).run()
        await app.queue.use("memory").pop(("mail",))
        assert (await app.queue.counts())["mail"] == QueueCounts(waiting=1, delayed=1, running=1)

        tester = CommandTester(app)
        result = await tester.run("queue:status")
        assert result.exit_code == 0
        assert "0:01:30" in result.output
        assert "1 failed job(s) on memory. Run queue:failed to" in result.output

        shown = json.loads((await tester.run("queue:status", "--json")).output)
        assert [(row["connection"], row["queue"]) for row in shown["queues"]] == [
            ("audit", "logs"),
            ("memory", "default"),
            ("memory", "mail"),
        ]
        assert shown["queues"][2] == {
            "connection": "memory",
            "queue": "mail",
            "waiting": 1,
            "delayed": 1,
            "running": 1,
            "oldest_seconds": 90,
        }
        assert shown["failed"] == {"memory": 1, "audit": 0}


async def test_the_metrics_have_queues_that_only_other_processes_use() -> None:
    app = _app()
    async with app:
        assert app.metrics is not None
        driver = app.queue.use("memory")
        envelope = await app.queue.dispatch(work(), queue="default")
        await driver.push(type(envelope)(id="1", job_name="status.work", payload={}, queue="other"))
        assert 'karu_queue_depth{queue="other"} 1' in await app.metrics.render_async()
        await driver.clear("other")
        assert 'karu_queue_depth{queue="other"} 0' in await app.metrics.render_async()


async def test_the_failed_jobs_are_limited_to_the_newest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("karu.queue.commands._FAILED_LIMIT", 2)
    app = _app()
    async with app:
        for number in range(3):
            await app.queue.dispatch(fail_once(number))
        await Worker(app.queue, stop_when_empty=True).run()
        tester = CommandTester(app)

        shown = (await tester.run("queue:failed")).output
        assert "newest 2 of 3" in shown
        assert "broken 2" in shown
        assert "broken 0" not in shown

        assert "newest" not in (await tester.run("queue:failed", "--limit=3")).output
        assert len(json.loads((await tester.run("queue:failed", "--json")).output)) == 3
        limited = json.loads((await tester.run("queue:failed", "--json", "--limit=1")).output)
        assert [row["exception"] for row in limited] == ["RuntimeError: broken 2"]


async def test_the_status_of_an_empty_connection_still_names_its_failed_jobs() -> None:
    app = _app(queue_connections={"audit": MemoryDriver()})
    async with app:
        await app.queue.dispatch(fail_once(1), connection="audit")
        await Worker(app.queue, connection="audit", stop_when_empty=True).run()
        shown = (await CommandTester(app).run("queue:status", "--connection=audit")).output
        assert "No jobs are waiting." in shown
        assert "1 failed job(s) on audit. Run queue:failed --connection=audit" in shown


async def test_a_connection_that_does_not_answer_does_not_hide_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _away() -> dict[str, QueueCounts]:
        raise ConnectionError("refused")

    broken = MemoryDriver()
    app = _app(queue_connections={"audit": broken})
    async with app:
        monkeypatch.setattr(broken, "counts", _away)
        await app.queue.dispatch(work(), queue="mail")
        result = await CommandTester(app).run("queue:status")
        assert result.exit_code == 1
        assert "mail" in result.output
        assert "The connection audit doesn't answer: ConnectionError: refused" in result.output


async def test_the_depth_is_left_out_while_the_store_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _hangs() -> dict[str, QueueCounts]:
        await asyncio.sleep(60)
        return {}

    app = _app()
    async with app:
        assert app.metrics is not None
        await app.queue.dispatch(work(), queue="mail")
        assert 'karu_queue_depth{queue="mail"} 1' in await app.metrics.render_async()
        monkeypatch.setattr("karu.metrics.collectors._STORE_TIMEOUT", 0.01)
        monkeypatch.setattr(app.queue.use("memory"), "counts", _hangs)
        assert "karu_queue_depth{" not in await app.metrics.render_async()


async def test_a_driver_that_cannot_count_is_named() -> None:
    class _Plain:
        async def push(self, envelope: Any) -> None: ...

    app = _app(queue_connections={"plain": _Plain()})
    async with app:
        tester = CommandTester(app)
        shown = (await tester.run("queue:status", "--connection=plain")).output
        assert "Can't tell what waits on: plain." in shown
        assert "No jobs are waiting" not in shown
        assert "waits on: plain.\n" in (await tester.run("queue:status")).output
        assert (
            "No jobs are waiting." in (await tester.run("queue:status", "--connection=sync")).output
        )
