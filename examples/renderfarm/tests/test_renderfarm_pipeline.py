"""In-process pipeline: split → batch → Worker → assemble → publish, on the memory connection."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from renderfarm_support import drain, rows

from karu import services_of
from karu.testing import TestClient
from renderfarm.pixels import frame_text, sha256_hex
from renderfarm.services.render_service import RenderService


async def _start(
    client: TestClient, frames: int = 6, poison: Sequence[int] = (), flaky: Sequence[int] = ()
):
    async with client.scope():
        service = services_of(RenderService)
        scene = await service.store_scene(name="t", filename="t.scene", content=b"x", frames=frames)
        return await service.start_render(scene, connection="memory", poison=poison, flaky=flaky)


async def test_all_frames_processed_exactly_once_and_assembled(client: TestClient) -> None:
    render = await _start(client, frames=6)
    async with client.scope():
        await drain(client)
        await drain(client, connection="database")  # queued listener goes to the default conn
        frames = await rows(client, "frames", render_id=render.id)
        assert [f["runs"] for f in frames] == [1] * 6
        assert {f["status"] for f in frames} == {"done"}
        done = (await rows(client, "renders", id=render.id))[0]
        assert done["status"] == "done"
        expected = "".join(frame_text(int(render.id or 0), n) for n in range(1, 7))
        assert done["checksum"] == sha256_hex(expected)
        out = client.app.storage.disk("local").path(done["output_path"])
        assert Path(out).read_text() == expected
        public = client.app.storage.disk("public")
        assert await public.exists(f"renders/{render.id}/thumb.txt")
        kinds = {e["kind"] for e in await rows(client, "render_events", render_id=render.id)}
        assert {
            "frame.processed",
            "render.assembling",
            "render.assembled",
            "render.completed",
            "render.published",
            "render.notified",
        } <= kinds
        # batch store (database-backed) reflects the run; in-process callbacks DO fire here
        batch = await client.app.queue.batches.find(str(done["batch_id"]))
        assert batch is not None and batch.finished() and batch.failed_jobs == 0
        assert {"batch.then", "batch.finally"} <= kinds
        assert await client.app.cache.get("renderfarm:stats:completed") == 1


async def test_poison_frame_fails_permanently_then_retry_completes(client: TestClient) -> None:
    render = await _start(client, frames=4, poison=[3], flaky=[2])
    async with client.scope():
        await drain(client)
        frames = {f["number"]: f for f in await rows(client, "frames", render_id=render.id)}
        assert frames[3]["status"] == "failed" and frames[3]["runs"] == 3  # tries=3
        assert frames[2]["status"] == "done" and frames[2]["runs"] == 2  # flaky: retried once
        assert (await rows(client, "renders", id=render.id))[0]["status"] == "failed"
        failed = await client.app.queue.use("memory").failed_jobs()
        assert len(failed) == 1
        batch = await client.app.queue.batches.find(
            str((await rows(client, "renders", id=render.id))[0]["batch_id"])
        )
        assert batch is not None and batch.failed_jobs == 1 and batch.allows_failures()
        kinds = [e["kind"] for e in await rows(client, "render_events", render_id=render.id)]
        assert "frame.failed" in kinds and "render.failed" in kinds and "batch.catch" in kinds

        # operator fixes the cause and retries through the manager (== `queue:retry <uuid>`)
        from karu import db

        await (
            db.table("frames")
            .where("render_id", render.id)
            .where("number", 3)
            .update({"poison": False})
        )
        await client.app.queue.retry_failed(str(failed[0]["uuid"]), connection="memory")
        await drain(client)
        assert (await rows(client, "renders", id=render.id))[0]["status"] == "done"
        assert await client.app.queue.use("memory").failed_jobs() == []
