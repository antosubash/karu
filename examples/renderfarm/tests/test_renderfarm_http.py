"""HTTP API in-process: uploads/validation, renders, SSE, storage routes, signed links."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from renderfarm_support import drain, rows

from karu.testing import TestClient, fake_file, fake_image
from renderfarm.jobs import RenderFrame


def _scene_form(name: str = "city", frames: int = 4) -> dict[str, Any]:
    return {"data": {"name": name, "frames": str(frames)}}


async def _upload(client: TestClient, frames: int = 4) -> int:
    res = await client.post(
        "/api/scenes",
        files={"scene": fake_file("city.scene", "frames=4\n", content_type="text/plain")},
        **_scene_form(frames=frames),
    )
    res.assert_created()
    return int(res.json()["id"])


async def test_scene_upload_validation_rules(client: TestClient) -> None:
    ok = await client.post(
        "/api/scenes",
        files={
            "scene": fake_file("a.scene", "x"),
            "preview": fake_image("p.png"),
        },
        **_scene_form(),
    )
    ok.assert_created()
    assert ok.json()["preview_url"].startswith("/storage/scenes/previews/")
    client.app.storage.disk("public")  # preview lands on the public disk
    assert (await client.get(ok.json()["preview_url"])).status_code == 200

    too_big = await client.post(
        "/api/scenes", files={"scene": fake_file("a.scene", b"x" * 70_000)}, **_scene_form()
    )
    assert too_big.status_code == 422 and "scene" in too_big.json()["errors"]
    bad_ext = await client.post(
        "/api/scenes", files={"scene": fake_file("evil.exe", "x")}, **_scene_form()
    )
    assert bad_ext.status_code == 422
    fake_png = await client.post(
        "/api/scenes",
        files={"scene": fake_file("a.scene", "x"), "preview": fake_file("p.png", "not an image")},
        **_scene_form(),
    )
    assert fake_png.status_code == 422 and "preview" in fake_png.json()["errors"]
    missing = await client.post("/api/scenes", data={"name": "n"})
    assert missing.status_code == 422
    too_many = await client.post(
        "/api/scenes",
        files={"scene": fake_file("a.scene", "x")},
        data={"name": "n", "frames": "9999"},
    )
    assert too_many.status_code == 422 and "frames" in too_many.json()["errors"]


async def test_scene_crud_soft_delete_and_pagination(client: TestClient) -> None:
    ids = [await _upload(client) for _ in range(3)]
    listing = (await client.get("/api/scenes?page=1")).json()
    assert listing["total"] == 3 and len(listing["items"]) == 3
    shown = (await client.get(f"/api/scenes/{ids[0]}")).json()
    assert shown["render_ids"] == []
    (await client.delete(f"/api/scenes/{ids[0]}")).assert_no_content()
    (await client.get(f"/api/scenes/{ids[0]}")).assert_not_found()
    assert (await client.get("/api/scenes")).json()["total"] == 2
    row = (await rows(client, "scenes", id=ids[0]))[0]
    assert row["deleted_at"] is not None  # soft delete keeps the row


async def test_start_render_dispatches_batch_and_hooks(client: TestClient) -> None:
    scene_id = await _upload(client, frames=3)
    with client.fake_queue() as fake:
        res = await client.post_json("/api/renders", {"scene_id": scene_id, "connection": "memory"})
        assert res.status_code == 202
        fake.assert_batched(lambda b: b.total_jobs == 3 and b.allows_failures())
        fake.assert_batched_job_times(RenderFrame, 3)
    await client.wait_background()
    kinds = {e["kind"] for e in await rows(client, "render_events", render_id=res.json()["id"])}
    assert {"render.dispatched", "render.accepted"} <= kinds  # after_response hook ran
    assert await client.app.cache.get("renderfarm:stats:started") == 1  # background task ran

    bad = await client.post_json("/api/renders", {"scene_id": 999, "connection": "memory"})
    assert bad.status_code == 422
    worse = await client.post_json("/api/renders", {"scene_id": scene_id, "connection": "kafka"})
    assert worse.status_code == 422


async def test_sse_progress_stream_and_404(client: TestClient) -> None:
    scene_id = await _upload(client, frames=3)
    created = await client.post_json("/api/renders", {"scene_id": scene_id, "connection": "memory"})
    render_id = created.json()["id"]
    await drain(client)
    await drain(client, connection="database")
    res = await client.get(f"/api/renders/{render_id}/events?poll=0.05")
    res.assert_ok()
    assert res.headers["content-type"].startswith("text/event-stream")
    assert res.headers["cache-control"] == "no-cache"
    frames = [f for f in res.text.split("\n\n") if f.strip()]
    events = [
        next(line[7:] for line in f.splitlines() if line.startswith("event: ")) for f in frames
    ]
    assert events[0] == "progress" and events[-1] == "done"
    final = json.loads(frames[-1].split("data: ", 1)[1])
    assert final["percent"] == 100.0 and final["status"] == "done"
    assert final["batch"]["finished"] is True
    (await client.get("/api/renders/9999/events")).assert_not_found()
    shown = (await client.get(f"/api/renders/{render_id}")).json()
    assert shown["timeline"] and shown["frames"] == {"done": 3}
    assert (await client.get(f"/api/renders/{render_id}/frames")).json()["frames"][0]["runs"] == 1
    assert (await client.get("/api/renders?status=done")).json()["total"] == 1


async def test_storage_routes_range_signed_urls_and_expiry(client: TestClient) -> None:
    scene_id = await _upload(client, frames=3)
    render_id = (
        await client.post_json("/api/renders", {"scene_id": scene_id, "connection": "memory"})
    ).json()["id"]
    (await client.get(f"/api/renders/{render_id}/links")).assert_status(409)  # not done yet
    await drain(client)
    await drain(client, connection="database")
    links = (await client.get(f"/api/renders/{render_id}/links")).json()

    # public disk via /storage: open, supports Range, nosniff + sandbox CSP
    thumb = await client.get(links["thumbnail_url"])
    thumb.assert_ok()
    assert thumb.headers["x-content-type-options"] == "nosniff"
    part = await client.get(links["thumbnail_url"], headers={"Range": "bytes=0-5"})
    part.assert_status(206)
    assert part.content == thumb.content[:6]
    assert part.headers["content-range"].startswith("bytes 0-5/")
    (await client.get(links["thumbnail_url"], headers={"Range": "bytes=9999-"})).assert_status(416)

    # private disk: no signature -> 403, signed temporary URL -> 200 + attachment filename
    (await client.get(f"/files/renders/{render_id}/output.txt")).assert_forbidden()
    signed = await client.get(links["storage_signed_url"])
    signed.assert_ok()
    assert 'filename="render.txt"' in signed.headers["content-disposition"]
    tampered = links["storage_signed_url"].replace("render.txt", "other.txt")
    (await client.get(tampered)).assert_forbidden()

    # signed *route* download with Range, then expiry via the controllable clock
    route = links["route_signed_url"].replace("http://localhost", "")
    full = await client.get(route)
    full.assert_ok()
    assert (await client.get(route, headers={"Range": "bytes=0-3"})).content == full.content[:4]
    (await client.get(f"/api/renders/{render_id}/download")).assert_forbidden()
    client.travel(timedelta(minutes=11))
    (await client.get(route)).assert_forbidden()
    (await client.get(links["storage_signed_url"])).assert_forbidden()


async def test_dashboard_ping_and_queue_admin(client: TestClient) -> None:
    page = await client.get("/")
    page.assert_ok()
    page.assert_see("EventSource")
    (await client.get("/api/ping")).assert_json({"status": "ok", "app": "renderfarm"})
    stats = (await client.get("/api/queue")).json()
    assert "database" in stats["connections"] and stats["connections"]["database"]["failed"] == 0
    assert (await client.get("/api/queue/failed")).json() == {"failed": []}
    (await client.post("/api/queue/failed/nope/retry")).assert_not_found()
    (await client.get("/up")).assert_ok()
