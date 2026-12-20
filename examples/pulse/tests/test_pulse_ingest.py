"""Ingest, auth, validation, error shape and middleware behaviour (in-process, SQLite)."""

from __future__ import annotations

from pulse_testkit import ADMIN, auth

from karu import db, lottery, model
from karu.testing import TestClient
from pulse.models import Event


def ev(metric: str = "cpu.load", value: float = 1.0, **kw: object) -> dict[str, object]:
    return {"metric": metric, "value": value, **kw}


async def test_ping_is_public(client: TestClient) -> None:
    res = await client.get("/api/ping")
    res.assert_ok()
    res.assert_json({"pong": True, "service": "pulse"})
    assert res.headers["cache-control"] == "no-store"


async def test_ingest_requires_api_key(client: TestClient) -> None:
    res = await client.post_json("/api/ingest", {"events": [ev()]})
    res.assert_status(401)
    body = res.json()["error"]
    assert body["code"] == "unauthenticated"
    assert body["request_id"]


async def test_ingest_accepts_batch_and_counts(client: TestClient, api_key: str) -> None:
    res = await client.post_json(
        "/api/ingest",
        {"events": [ev(value=1), ev(value=2), ev("mem.used", 3)]},
        headers=auth(api_key),
    )
    res.assert_status(202)
    assert res.json() == {"accepted": 3, "duplicates": 0, "rejected": []}
    assert res.headers["x-ratelimit-limit"] == "1000"
    async with client.app.scope():
        assert await db.table("events").count() == 3


async def test_ingest_is_idempotent_with_event_id(client: TestClient, api_key: str) -> None:
    payload = {"events": [ev(event_id="a-1"), ev(event_id="a-2")]}
    first = await client.post_json("/api/ingest", payload, headers=auth(api_key))
    again = await client.post_json("/api/ingest", payload, headers=auth(api_key))
    assert first.json()["accepted"] == 2
    assert again.json() == {"accepted": 0, "duplicates": 2, "rejected": []}
    async with client.app.scope():
        assert await db.table("events").count() == 2


async def test_trim_and_empty_string_conversion(client: TestClient, api_key: str) -> None:
    res = await client.post_json(
        "/api/ingest",
        {"events": [ev("  cpu.load  ", 5, unit="", tags={"host": "  web-1 "})]},
        headers=auth(api_key),
    )
    res.assert_status(202)
    async with client.app.scope():
        row = await model.query(Event).first()
    assert row is not None
    assert row.metric == "cpu.load"
    assert row.tags == {"host": "web-1"}  # unit="" became None and was dropped


async def test_validation_errors_use_envelope(client: TestClient, api_key: str) -> None:
    res = await client.post_json(
        "/api/ingest", {"events": [{"metric": "bad metric!", "value": "x"}]}, headers=auth(api_key)
    )
    res.assert_status(422)
    err = res.json()["error"]
    assert err["code"] == "validation_failed"
    assert err["details"]


async def test_future_events_are_rejected_individually(client: TestClient, api_key: str) -> None:
    res = await client.post_json(
        "/api/ingest",
        {"events": [ev(), ev(ts="2999-01-01T00:00:00Z")]},
        headers=auth(api_key),
    )
    body = res.json()
    assert body["accepted"] == 1
    assert body["rejected"] == [{"index": 1, "reason": "timestamp is in the future"}]


async def test_lottery_samples_raw_payloads(client: TestClient, api_key: str) -> None:
    with lottery.always_win():
        await client.post_json("/api/ingest", {"events": [ev()]}, headers=auth(api_key))
    with lottery.always_lose():
        await client.post_json("/api/ingest", {"events": [ev()]}, headers=auth(api_key))
    async with client.app.scope():
        assert await db.table("event_samples").count() == 1


async def test_unknown_route_and_method_are_json(client: TestClient) -> None:
    res = await client.get("/api/nope")
    res.assert_status(404)
    assert res.json()["error"]["code"] == "not_found"
    res = await client.get("/api/ingest", headers={"Accept": "text/html"})
    res.assert_status(405)
    assert res.json()["error"]["code"] == "method_not_allowed"


async def test_admin_requires_token(client: TestClient) -> None:
    (await client.get("/api/admin/keys")).assert_status(401)
    (await client.get("/api/admin/keys", headers=auth("wrong"))).assert_status(401)
    (await client.get("/api/admin/keys", headers=auth(ADMIN))).assert_ok()
