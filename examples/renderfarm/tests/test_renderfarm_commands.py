"""Console commands, --isolated locking, process/task/event/model/factory features."""

from __future__ import annotations

import asyncio

from renderfarm_support import drain, rows

from karu import db, model, process, task
from karu.testing import TestClient
from renderfarm.factories import SceneFactory
from renderfarm.models import Render, Scene
from renderfarm.pixels import frame_text


async def _run(client: TestClient, line: str):
    return await client.command().run(*line.split())


async def test_demo_stats_and_queue_commands(client: TestClient) -> None:
    res = await _run(client, "renderfarm:demo --frames=3 --connection=memory --poison=2")
    assert res.exit_code == 0 and "render_id=1" in res.output
    await drain(client)
    stats = await _run(client, "renderfarm:stats")
    assert stats.exit_code == 0 and "failed" in stats.output
    failed = await _run(client, "queue:failed --connection=memory --json")
    assert '"job":"renderfarm.frame.render"' in failed.output
    assert (await _run(client, "queue:retry all --connection=memory")).exit_code == 0
    cleared = await _run(client, "queue:clear --queue=frames --connection=memory")
    assert cleared.exit_code == 0
    await _run(client, "renderfarm:probe --kind=fail --key=z --connection=memory")
    await drain(client, queues=("probe",))
    assert (await _run(client, "queue:flush --connection=memory")).exit_code == 0
    assert "No failed jobs" in (await _run(client, "queue:failed --connection=memory")).output
    bad = await _run(client, "renderfarm:probe --kind=nope")
    assert bad.exit_code == 1
    assert "make:job" in (await _run(client, "list")).output


async def test_isolated_command_runs_once_under_concurrency(client: TestClient) -> None:
    runs = await asyncio.gather(
        _run(client, "renderfarm:sweep --hold=0.3 --isolated=7"),
        _run(client, "renderfarm:sweep --hold=0.3 --isolated=7"),
    )
    assert sorted(r.exit_code for r in runs) == [0, 7]
    assert len(await rows(client, "probe_runs", kind="sweep-start")) == 1
    assert any("already running" in r.output for r in runs)
    # lock released afterwards → runs again
    assert (await _run(client, "renderfarm:sweep --isolated")).exit_code == 0
    assert len(await rows(client, "probe_runs", kind="sweep-start")) == 2


async def test_sweep_finalizes_settled_renders(client: TestClient) -> None:
    await _run(client, "renderfarm:demo --frames=2 --connection=memory")
    async with client.scope():
        # simulate a lost finalisation: frames done on disk/DB but status never advanced
        await drain(client, queues=("frames",))
        await db.table("renders").where("id", 1).update({"status": "running"})
        await db.table("frames").where("render_id", 1).update({"status": "done"})
    out = await _run(client, "renderfarm:sweep")
    assert "claimed" in out.output or "waiting" in out.output


async def test_process_pipe_pool_task_primitives(client: TestClient) -> None:
    from renderfarm.jobs.render_frame import pipe_render

    result = await pipe_render(1, 2, 0)
    assert result.successful and result.stdout.split()[0]
    pool = await process.pool({"a": ["echo", "a"], "b": ["echo", "b"]})
    assert pool.successful and pool["b"].stdout.strip() == "b"
    async with client.scope():
        doubled = await task.map(range(5), lambda n: n * 2, concurrency=2)
        assert doubled == [0, 2, 4, 6, 8]
        first, second = await task.both(lambda: 1, lambda: 2)
        assert (first, second) == (1, 2)
        assert await task.first(lambda: task.sleep(5), lambda: "fast") == "fast"
    with client.fake_process() as fake:
        fake.fake("*", fake.result(stdout="deadbeef  -\n"))
        res = await pipe_render(1, 1, 0)
        assert res.stdout.startswith("deadbeef")
        fake.assert_ran(lambda cmd, _result: "sha256sum" in cmd)
    assert frame_text(1, 2) == frame_text(1, 2)


async def test_models_relations_factories_seeders_and_listeners(client: TestClient) -> None:
    async with client.scope():
        scenes = await SceneFactory().count(2).create()
        assert len(scenes) == 2
        await client.app.seeder().run()
        assert await model.query(Scene).count() == 5  # 2 factory + 3 seeded
        scene = scenes[0]
        render = await model.create(
            Render,
            {"scene_id": scene.id, "total_frames": 1, "status": "queued", "connection": "memory"},
        )
        await model.load(scene, "renders")
        assert [r.id for r in scene.renders] == [render.id]
        await model.load(render, "scene", "frames")
        assert render.scene is not None and render.scene.id == scene.id
    listeners = (await _run(client, "event:list")).output
    assert "JobFailed" in listeners and "RenderCompleted" in listeners
    assert "renders.events" in (await _run(client, "route:list")).output
