"""SSE dashboard stream, signed share links and the tick -> hub -> subscriber pipeline."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

from pulse_testkit import auth

from karu.testing import TestClient
from pulse.hub import LiveHub
from pulse.ticks import rollup_tick


def parse_sse(raw: str) -> list[dict[str, str]]:
    frames = []
    for block in raw.strip().split("\n\n"):
        frame: dict[str, str] = {}
        for line in block.splitlines():
            if line.startswith(":"):
                frame.setdefault("comment", line[1:].strip())
            else:
                name, _, value = line.partition(": ")
                frame[name] = value
        frames.append(frame)
    return frames


async def _share(client: TestClient, key: str, **body: object) -> str:
    res = await client.post_json("/api/share", body, headers=auth(key))
    res.assert_ok()
    return str(res.json()["url"])


async def test_share_link_streams_snapshot_then_live_frames(
    client: TestClient, api_key: str
) -> None:
    events = [{"metric": "cpu.load", "value": v} for v in (10, 20)]
    (
        await client.post_json("/api/ingest", {"events": events}, headers=auth(api_key))
    ).assert_status(202)
    async with client.app.scope():
        await rollup_tick(force=True)

    url = await _share(client, api_key, metric="cpu.load", limit=2)
    hub = client.app.services_of(LiveHub)

    async def produce() -> None:
        while hub.subscriber_count == 0:
            await asyncio.sleep(0.01)
        for n in (3, 4):
            hub.publish({"metric": "cpu.load", "bucket": f"b{n}", "count": n, "sum": 1.0})
            hub.publish({"metric": "other", "bucket": "x", "count": 1, "sum": 1.0})  # filtered out

    producer = asyncio.create_task(produce())
    res = await asyncio.wait_for(client.get(url), 10)
    await producer
    res.assert_ok()
    assert res.headers["content-type"].startswith("text/event-stream")
    assert res.headers["x-accel-buffering"] == "no"
    frames = parse_sse(res.text)
    kinds = [f.get("event") for f in frames if "event" in f]
    assert kinds == ["snapshot", "rollup", "rollup", "end"]
    snap = json.loads(next(f["data"] for f in frames if f.get("event") == "snapshot"))
    assert snap["metric"] == "cpu.load" and snap["count"] == 2
    assert [json.loads(f["data"])["count"] for f in frames if f.get("event") == "rollup"] == [3, 4]
    assert hub.subscriber_count == 0  # subscription released when the stream ended


async def test_stream_rejects_unsigned_tampered_and_expired(
    client: TestClient, api_key: str
) -> None:
    (await client.get("/api/stream")).assert_status(403)
    url = await _share(client, api_key, ttl_seconds=30, limit=1)
    (await client.get(url.replace("limit=1", "limit=9999"))).assert_status(403)
    client.travel(timedelta(seconds=120))
    res = await client.get(url)
    res.assert_status(403)
    assert res.json()["error"]["code"] == "forbidden"


async def test_stream_endpoint_is_not_throttled_or_keyed(client: TestClient, api_key: str) -> None:
    url = await _share(client, api_key, limit=1)
    hub = client.app.services_of(LiveHub)

    async def produce() -> None:
        while hub.subscriber_count == 0:
            await asyncio.sleep(0.01)
        hub.publish({"metric": "m", "bucket": "b", "count": 1, "sum": 1.0})

    task = asyncio.create_task(produce())
    res = await asyncio.wait_for(client.get(url), 10)
    await task
    assert "x-ratelimit-limit" not in res.headers


def test_hub_drops_oldest_when_consumer_lags() -> None:
    from pulse.hub import Subscription

    sub = Subscription(None)
    for i in range(300):
        sub.offer({"i": i})
    assert sub.queue.qsize() == 256 and sub.dropped == 44
    assert sub.queue.get_nowait() == {"i": 44}
