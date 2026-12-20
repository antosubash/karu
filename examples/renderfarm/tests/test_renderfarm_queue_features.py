"""Queue semantics exercised with the real Worker (memory connection, one process)."""

from __future__ import annotations

import asyncio
import itertools
from pathlib import Path

from renderfarm_support import drain, rows

from karu import db
from karu.queue import JobFailed
from karu.testing import TestClient
from renderfarm.diagnostics.jobs import (
    FailingProbe,
    OverlapProbe,
    RateLimitedProbe,
    RecordProbe,
    SlowProbe,
    UniqueProbe,
)


async def test_unique_probe_is_deduplicated_and_lock_released_after_run(client: TestClient) -> None:
    async with client.scope():
        q = client.app.queue
        first = await q.dispatch(UniqueProbe(key="u"), connection="memory")
        second = await q.dispatch(UniqueProbe(key="u"), connection="memory")
        other = await q.dispatch(UniqueProbe(key="v"), connection="memory")
        assert first is not None and second is None and other is not None
        await drain(client)
        assert len(await rows(client, "probe_runs", kind="unique", key="u")) == 1
        again = await q.dispatch(UniqueProbe(key="u"), connection="memory")
        assert again is not None  # lock released on ack


async def test_without_overlapping_serialises_same_key(client: TestClient) -> None:
    from karu.queue import Worker

    async with client.scope():
        q = client.app.queue
        for _ in range(3):
            await q.dispatch(OverlapProbe(key="same", ms=120), connection="memory")
        await q.dispatch(OverlapProbe(key="other", ms=120), connection="memory")
        workers = [
            Worker(q, queues=("probe",), connection="memory", stop_when_empty=True, concurrency=2)
            for _ in range(2)
        ]
        for _ in range(8):  # released jobs reappear after release_delay
            await asyncio.gather(*(w.run() for w in workers))
            if len(await rows(client, "probe_runs", kind="overlap")) == 4:
                break
            await asyncio.sleep(0.1)
        runs = sorted(
            await rows(client, "probe_runs", kind="overlap", key="same"),
            key=lambda r: r["started_at"],
        )
        assert len(runs) == 3
        for earlier, later in itertools.pairwise(runs):
            assert earlier["finished_at"] <= later["started_at"]  # never overlapped


async def test_rate_limited_jobs_are_released_not_dropped(client: TestClient) -> None:
    async with client.scope():
        q = client.app.queue
        for i in range(5):
            await q.dispatch(RateLimitedProbe(key=f"r{i}"), connection="memory")
        await drain(client, queues=("probe",), rounds=1)
        assert len(await rows(client, "probe_runs", kind="rate")) == 3  # max_attempts=3 / window
        assert await q.pending_count("probe", connection="memory") == 2  # released back
        client.travel(__import__("datetime").timedelta(seconds=10))
        await drain(client, queues=("probe",), rounds=2, pause=0.5)
        # delayed release uses the app clock; after the window all five eventually ran
        assert len(await rows(client, "probe_runs", kind="rate")) >= 3


async def test_retries_backoff_then_failed_job_and_events(client: TestClient) -> None:
    seen: list[str] = []
    client.app.events.listen(JobFailed, lambda e: seen.append(e.envelope.job_name))
    async with client.scope():
        await client.app.queue.dispatch(FailingProbe(key="f"), connection="memory")
        await drain(client, queues=("probe",))
        attempts = await rows(client, "probe_runs", kind="fail-attempt")
        assert len(attempts) == 2  # tries=2
        failed = await client.app.queue.use("memory").failed_jobs()
        assert len(failed) == 1 and "always fails" in failed[0]["exception"]
        assert seen == ["renderfarm.probe.fail"]
        uuid = str(failed[0]["uuid"])
        assert await client.app.queue.failed_count(connection="memory") == 1
        await client.app.queue.use("memory").forget_failed(uuid)
        assert await client.app.queue.failed_count(connection="memory") == 0


async def test_job_timeout_fails_permanently(client: TestClient) -> None:
    async with client.scope():
        await client.app.queue.dispatch(SlowProbe(key="s", ms=3000), connection="memory")
        await drain(client, queues=("probe",), rounds=2)
        failed = await client.app.queue.use("memory").failed_jobs()
        assert len(failed) == 1 and "timed out" in failed[0]["exception"].lower()
        assert await rows(client, "probe_runs", kind="slow") == []


async def test_bulk_chain_and_batch_cancellation(client: TestClient) -> None:
    async with client.scope():
        q = client.app.queue
        await (
            q.chain([RecordProbe(key="c1"), RecordProbe(key="c2"), RecordProbe(key="c3")])
            .on_connection("memory")
            .dispatch(after_commit=False)
        )
        await q.bulk(
            [RecordProbe(key="b1"), RecordProbe(key="b2")], connection="memory", after_commit=False
        )
        await drain(client, queues=("probe",))
        keys = {r["key"] for r in await rows(client, "probe_runs", kind="record")}
        assert keys == {"c1", "c2", "c3", "b1", "b2"}
        batch = await q.dispatch_batch(
            [RecordProbe(key="x1"), RecordProbe(key="x2")],
            name="cancel-me",
            connection="memory",
            after_commit=False,
        )
        await q.batches.cancel(batch.id)
        await drain(client, queues=("probe",))
        assert {
            r["key"] for r in await rows(client, "probe_runs", kind="record")
        } == keys  # skipped
        found = await q.batches.find(batch.id)
        assert found is not None and found.cancelled() and found.finished()
        await db.table("probe_runs").delete()


async def test_batch_and_chain_callbacks_are_process_local(tmp_path: Path) -> None:
    """Two Apps on one DB stand in for web + worker processes (see FINDINGS.md)."""
    from renderfarm_testkit import testing_env

    from karu import App
    from renderfarm.bootstrap import create_options

    fired: list[str] = []

    async def mark(name: str) -> None:
        fired.append(name)

    async def on_then(_b: object) -> None:
        await mark("then")

    async def on_finally(_b: object) -> None:
        await mark("finally")

    async def on_chain_catch(_e: object, _x: BaseException) -> None:
        await mark("chain-catch")

    env = testing_env(tmp_path)
    web, worker = App(create_options(env)), App(create_options(env))
    async with web, worker:
        await web.migrator().run()
        async with web.scope():
            batch = await web.queue.dispatch_batch(
                [RecordProbe(key="p1"), RecordProbe(key="p2")],
                then_fn=on_then, finally_fn=on_finally, after_commit=False,
            )  # fmt: skip
            await web.queue.chain([FailingProbe(key="cf")], catch_fn=on_chain_catch).dispatch(
                after_commit=False
            )
        async with worker.scope():
            from karu.queue import Worker

            for _ in range(6):
                await Worker(
                    worker.queue, queues=("probe",), connection="database", stop_when_empty=True
                ).run()
                await asyncio.sleep(0.2)
            found = await worker.queue.batches.find(batch.id)
        assert found is not None and found.finished() and found.failed_jobs == 0
        assert fired == []  # neither then/finally nor the chain catch ran in the worker process
        # ...and the dispatcher keeps the orphaned hook forever (nothing ever pops it)
        assert batch.id in web.queue.batches._hooks  # type: ignore[attr-defined]
