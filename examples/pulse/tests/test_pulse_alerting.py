"""Rollups, alert evaluation, queued fan-out and webhook delivery (memory queue + HttpFake)."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from pulse_testkit import auth, make_env

from karu import App, db, model
from karu.config import read_testing_env
from karu.queue import Worker
from karu.testing import TestClient
from pulse.bootstrap import create_options
from pulse.jobs import sign_body
from pulse.models import Alert, Delivery
from pulse.ticks import rollup_tick, rollup_work


@pytest.fixture
async def mq(tmp_path: Path) -> AsyncIterator[TestClient]:
    """Client whose queue is the in-memory driver so a Worker can drain it in-process."""
    env = make_env(tmp_path, QUEUE_DRIVER="memory", PULSE_ALERT_COOLDOWN="60s")
    app = App(create_options(read_testing_env(env)))
    async with TestClient(app) as c:
        await app.migrator().run()
        yield c
    await app.close()


async def _drain(c: TestClient) -> int:
    return await Worker(c.app.queue, queues=("alerts", "webhooks"), stop_when_empty=True).run()


async def _setup(c: TestClient, key: str, threshold: float = 50.0) -> None:
    (
        await c.post_json(
            "/api/rules",
            {"name": "hot", "metric": "cpu.load", "threshold": threshold},
            headers=auth(key),
        )
    ).assert_created()
    (
        await c.post_json(
            "/api/webhooks",
            {"name": "ops", "url": "http://hooks.test/pulse", "secret": "topsecret-123"},
            headers=auth(key),
        )
    ).assert_created()
    events = [{"metric": "cpu.load", "value": v} for v in (80, 90, 100)]
    (await c.post_json("/api/ingest", {"events": events}, headers=auth(key))).assert_status(202)


@pytest.fixture
async def key(mq: TestClient) -> str:
    from pulse.keys import issue_key

    async with mq.app.scope():
        return (await issue_key("t", 1000))[1]


async def test_rollup_is_idempotent_and_aggregates(mq: TestClient, key: str) -> None:
    await _setup(mq, key)
    async with mq.app.scope():
        await rollup_work(15)
        await rollup_work(15)  # re-running must not double count
        rows = await db.table("rollups").get()
    assert len(rows) == 1
    assert rows[0]["count"] == 3 and rows[0]["sum"] == 270 and rows[0]["max"] == 100
    res = await mq.get("/api/rollups?metric=cpu.load", headers=auth(key))
    item = res.json()["data"][0]
    assert item["avg"] == "90.0000"


async def test_alert_fan_out_and_signed_delivery(mq: TestClient, key: str) -> None:
    await _setup(mq, key)
    with mq.fake_http() as http:
        http.fake("http://hooks.test/*", http.response(json={"ok": True}))
        async with mq.app.scope():
            await rollup_work(15)
        processed = await _drain(mq)
        assert processed == 2  # queued listener + one DeliverWebhook job
        http.assert_sent_count(1)
        req, _ = http.recorded()[0]
        expected = sign_body("topsecret-123", req.content)
        assert req.headers["x-pulse-signature"] == expected
        assert hmac.compare_digest(
            expected,
            "sha256=" + hmac.new(b"topsecret-123", req.content, hashlib.sha256).hexdigest(),
        )
    async with mq.app.scope():
        delivery = await model.query(Delivery).first()
    assert delivery is not None and delivery.status == "delivered" and delivery.attempts == 1


async def test_alert_cooldown_prevents_duplicate_alerts(mq: TestClient, key: str) -> None:
    await _setup(mq, key)
    async with mq.app.scope():
        await rollup_work(15)
        await rollup_work(15)
        assert await model.query(Alert).count() == 1
    mq.travel(timedelta(seconds=61))
    async with mq.app.scope():
        await rollup_work(15)
        assert await model.query(Alert).count() == 2


async def test_below_threshold_does_not_alert(mq: TestClient, key: str) -> None:
    await _setup(mq, key, threshold=95.0)  # avg is 90
    async with mq.app.scope():
        await rollup_work(15)
        assert await model.query(Alert).count() == 0


async def test_delivery_retries_then_succeeds(mq: TestClient, key: str) -> None:
    await _setup(mq, key)
    with mq.fake_http() as http:
        http.sequence(
            [http.response(status=503), http.response(status=200, json={})],
            pattern="http://hooks.test/*",
        )
        async with mq.app.scope():
            await rollup_work(15)
        await _drain(mq)
        mq.travel(timedelta(seconds=5))  # past the 0.5s backoff on the frozen clock
        await _drain(mq)
        http.assert_sent_count(2)
    async with mq.app.scope():
        delivery = await model.query(Delivery).first()
    assert delivery is not None
    assert (delivery.status, delivery.attempts) == ("delivered", 2)


async def test_delivery_marked_failed_after_exhausting_tries(mq: TestClient, key: str) -> None:
    await _setup(mq, key)

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow receiver", request=request)

    with mq.fake_http() as http:
        http.fake("http://hooks.test/*", boom)
        async with mq.app.scope():
            await rollup_work(15)
        for _ in range(6):
            await _drain(mq)
            mq.travel(timedelta(seconds=10))
    async with mq.app.scope():
        delivery = await model.query(Delivery).first()
    assert delivery is not None
    assert delivery.status == "failed"
    assert delivery.attempts == 4
    assert "slow receiver" in (delivery.last_error or "")


async def test_fan_out_without_endpoints_is_noop(mq: TestClient, key: str) -> None:
    (
        await mq.post_json(
            "/api/rules", {"name": "h", "metric": "cpu.load", "threshold": 1}, headers=auth(key)
        )
    ).assert_created()
    (
        await mq.post_json(
            "/api/ingest", {"events": [{"metric": "cpu.load", "value": 5}]}, headers=auth(key)
        )
    ).assert_status(202)
    async with mq.app.scope():
        await rollup_work(15)
    assert await _drain(mq) == 1
    async with mq.app.scope():
        assert await model.query(Delivery).count() == 0


async def test_tick_publishes_only_changed_buckets(mq: TestClient, key: str) -> None:
    from pulse.hub import LiveHub

    await _setup(mq, key)
    hub = mq.app.services_of(LiveHub)
    async with hub.subscribe("cpu.load") as sub:
        async with mq.app.scope():
            await rollup_tick(force=True)
            await rollup_tick(force=True)  # nothing changed => no second frame
        assert sub.queue.qsize() == 1
        frame = await sub.next(1)
    assert frame is not None and frame["count"] == 3


async def test_rule_patch_uses_sometimes(mq: TestClient, key: str) -> None:
    await _setup(mq, key)
    res = await mq.request("PATCH", "/api/rules/1", json={"active": False}, headers=auth(key))
    res.assert_ok()
    data = res.json()["data"]
    assert data["active"] is False and data["name"] == "hot" and data["threshold"] == 50.0
    (await mq.request("PATCH", "/api/rules/1", json={}, headers=auth(key))).assert_status(422)
    (
        await mq.request("PATCH", "/api/rules/99", json={"active": True}, headers=auth(key))
    ).assert_not_found()
