"""`queue:work --sleep`, many jobs in one go on Redis, and long values in tables."""

from __future__ import annotations

import io
from typing import Any

import pytest
from rich.console import Console as RichConsole

from karu import App, Options
from karu.config import read_testing_env
from karu.console import ConsoleContext
from karu.queue import JobEnvelope, RedisDriver, Worker
from karu.testing import CommandTester
from karu.testing.services import require_redis


@pytest.mark.parametrize(("options", "pause"), [((), 0.5), (("--sleep=3",), 3.0)])
async def test_the_pause_of_an_idle_worker_can_be_set(
    options: tuple[str, ...], pause: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []

    async def _run(worker: Worker) -> int:
        pauses.append(worker._max_sleep)
        return 0

    monkeypatch.setattr(Worker, "run", _run)
    async with App(Options(env=read_testing_env({"QUEUE_DRIVER": "memory"}))) as app:
        assert (await CommandTester(app).run("queue:work", "--once", *options)).exit_code == 0
    assert pauses == [pause]


async def test_many_jobs_are_sent_to_redis_together(monkeypatch: pytest.MonkeyPatch) -> None:
    from redis.asyncio import Redis

    client = Redis.from_url(require_redis())
    driver = RedisDriver(client, prefix="bulk_test:")
    calls = 0
    send = client.eval

    async def _send_twice(*args: Any) -> Any:
        """Do what the client does when the first reply is lost."""
        nonlocal calls
        calls += 1
        await send(*args)
        return await send(*args)

    try:
        await driver.clear("bulk")
        sent = [
            JobEnvelope(id=str(n), job_name="noop", payload={"n": n}, queue="bulk")
            for n in range(1201)
        ]
        with monkeypatch.context() as patch:
            patch.setattr(client, "eval", _send_twice)
            receipts = await driver.bulk(sent)
        assert calls == 3
        assert len(set(receipts)) == 1201
        ready = await client.lrange("bulk_test:queue:bulk", 0, -1)
        assert [int(job_id) for job_id in ready] == list(range(1201))
        popped = await driver.pop(("bulk",))
        assert popped is not None
        assert popped[1].payload == {"n": 0}
        await driver.ack(popped[0])
        assert await driver.bulk([]) == []
    finally:
        for key in await driver.scan_keys():
            await client.delete(key)
        await client.aclose()


def test_a_long_value_in_a_table_is_wrapped_and_not_cut() -> None:
    out = io.StringIO()
    value = "x" * 300
    context = ConsoleContext(console=RichConsole(file=out, width=80))
    context.table(("Field", "Value"), [("Payload", value)])
    assert "…" not in out.getvalue()
    assert out.getvalue().count("x") == 300
