"""Read APIs, caching, throttling, CORS, TrustHosts, commands, schedule and replica routing."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

import pytest
from pulse_testkit import ADMIN, auth, make_env

from karu import App, StartupError, db, model
from karu.config import read_testing_env
from karu.testing import TestClient
from pulse.bootstrap import create_options
from pulse.models import ApiKey
from pulse.telemetry import RoutingStats
from pulse.ticks import rollup_work


async def _ingest(client: TestClient, key: str, metric: str, values: list[float]) -> None:
    events = [{"metric": metric, "value": v} for v in values]
    (await client.post_json("/api/ingest", {"events": events}, headers=auth(key))).assert_status(
        202
    )


async def test_cursor_pagination_over_events(client: TestClient, api_key: str) -> None:
    await _ingest(client, api_key, "m", [float(i) for i in range(7)])
    seen: list[float] = []
    cursor = ""
    pages = 0
    while True:
        res = await client.get(f"/api/events?limit=3&cursor={cursor}", headers=auth(api_key))
        res.assert_ok()
        body = res.json()
        seen += [item["value"] for item in body["items"]]
        pages += 1
        if not body["has_more"]:
            break
        cursor = body["next_cursor"]
    assert pages == 3 and seen == [6.0, 5.0, 4.0, 3.0, 2.0, 1.0, 0.0]


async def test_query_validation_and_bad_cursor(client: TestClient, api_key: str) -> None:
    res = await client.get("/api/events?limit=9999", headers=auth(api_key))
    res.assert_status(422)
    assert "limit" in res.json()["error"]["details"]
    res = await client.get("/api/events?cursor=%%%garbage", headers=auth(api_key))
    res.assert_status(400)
    assert res.json()["error"]["code"] == "bad_request"
    res = await client.get("/api/events?metric=bad%20metric", headers=auth(api_key))
    res.assert_status(422)


async def test_export_streams_ndjson(client: TestClient, api_key: str) -> None:
    await _ingest(client, api_key, "m", [1, 2, 3])
    res = await client.get("/api/events/export?metric=m", headers=auth(api_key))
    res.assert_ok()
    assert res.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(x) for x in res.text.splitlines()]
    assert [x["value"] for x in lines] == [1.0, 2.0, 3.0]


async def test_summary_is_stale_while_revalidate(client: TestClient, api_key: str) -> None:
    await _ingest(client, api_key, "m", [1, 2])
    first = (await client.get("/api/summary", headers=auth(api_key))).json()["data"]
    assert first["events"] == 2 and first["events_human"] == "2"
    await _ingest(client, api_key, "m", [3])
    again = (await client.get("/api/summary", headers=auth(api_key))).json()["data"]
    assert again["events"] == 2  # fresh window: served from cache
    client.travel(timedelta(seconds=10))  # stale, not expired
    stale = (await client.get("/api/summary", headers=auth(api_key))).json()["data"]
    assert stale["events"] == 2  # stale value served immediately...
    # NOTE: client.wait_background() does NOT cover the SWR refresh task (FINDINGS #SWR), so poll.
    refreshed = stale
    for _ in range(50):
        await asyncio.sleep(0.02)
        refreshed = (await client.get("/api/summary", headers=auth(api_key))).json()["data"]
        if refreshed["events"] == 3:
            break
    assert refreshed["events"] == 3  # ...while a background refresh repopulated the cache


async def test_metrics_list_uses_remember(client: TestClient, api_key: str) -> None:
    await _ingest(client, api_key, "a.one", [1])
    await _ingest(client, api_key, "b.two", [1, 2])
    async with client.app.scope():
        await rollup_work(15)
    data = (await client.get("/api/metrics", headers=auth(api_key))).json()["data"]
    assert [(m["metric"], m["events"]) for m in data] == [("a.one", 1), ("b.two", 2)]


async def test_per_key_rate_limit(client: TestClient) -> None:
    res = await client.post_json(
        "/api/admin/keys", {"name": "tiny", "rate_limit": 3}, headers=auth(ADMIN)
    )
    res.assert_created()
    body = res.json()
    assert "key_hash" not in json.dumps(body)  # hidden column never serialized
    key = body["key"]
    for i in range(3):
        ok = await client.get("/api/me", headers=auth(key))
        ok.assert_ok()
        assert ok.headers["x-ratelimit-remaining"] == str(2 - i)
    blocked = await client.get("/api/me", headers=auth(key))
    blocked.assert_status(429)
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert int(blocked.headers["retry-after"]) >= 1
    other = (
        await client.post_json(
            "/api/admin/keys", {"name": "o", "rate_limit": 3}, headers=auth(ADMIN)
        )
    ).json()
    (await client.get("/api/me", headers=auth(other["key"]))).assert_ok()  # separate bucket
    client.travel(timedelta(seconds=61))
    (await client.get("/api/me", headers=auth(key))).assert_ok()


async def test_revoked_key_stops_working(client: TestClient) -> None:
    created = (await client.post_json("/api/admin/keys", {"name": "r"}, headers=auth(ADMIN))).json()
    (await client.get("/api/me", headers=auth(created["key"]))).assert_ok()  # warms the cache
    (
        await client.delete(f"/api/admin/keys/{created['data']['id']}", headers=auth(ADMIN))
    ).assert_no_content()
    (await client.get("/api/me", headers=auth(created["key"]))).assert_status(401)


async def test_admin_key_creation_validation(client: TestClient) -> None:
    res = await client.post_json(
        "/api/admin/keys", {"name": "   ", "rate_limit": 0}, headers=auth(ADMIN)
    )
    res.assert_status(422)
    assert set(res.json()["error"]["details"]) == {"name", "rate_limit"}


async def test_webhook_secret_is_encrypted_at_rest_and_hidden(
    client: TestClient, api_key: str
) -> None:
    res = await client.post_json(
        "/api/webhooks",
        {"name": "n", "url": "https://h.example/x", "secret": "supersecret-1"},
        headers=auth(api_key),
    )
    res.assert_created()
    assert "supersecret-1" not in res.text
    async with client.app.scope():
        raw = await db.table("webhook_endpoints").first()
    assert raw is not None and raw["secret"] != "supersecret-1"


# ---------------------------------------------------------------- CORS / hosts


async def _boot(tmp_path: Path, **extra: str) -> App:
    return App(create_options(read_testing_env(make_env(tmp_path, **extra))))


async def test_cors_allows_configured_origin_only(tmp_path: Path) -> None:
    app = await _boot(tmp_path, CORS_ALLOWED_ORIGINS="https://dash.example.com")
    async with TestClient(app) as c:
        ok = await c.get("/api/ping", headers={"Origin": "https://dash.example.com"})
        assert ok.headers["access-control-allow-origin"] == "https://dash.example.com"
        bad = await c.get("/api/ping", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in bad.headers
        pre = await c.options(
            "/api/ingest",
            headers={"Origin": "https://dash.example.com", "Access-Control-Request-Method": "POST"},
        )
        assert pre.status_code == 204
        deny = await c.options(
            "/api/ingest",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        assert deny.status_code == 403


async def test_cors_credentials_with_wildcard_fails_fast(tmp_path: Path) -> None:
    with pytest.raises(StartupError, match="allow_credentials"):
        await _boot(tmp_path, CORS_ALLOWED_ORIGINS="*", CORS_ALLOW_CREDENTIALS="true")
    with pytest.raises(StartupError, match="allow_credentials"):
        await _boot(tmp_path, CORS_ALLOW_CREDENTIALS="true")  # no origins at all


async def test_trust_hosts_enforced_in_production(tmp_path: Path) -> None:
    app = await _boot(
        tmp_path,
        APP_ENV="production",
        APP_URL="http://pulse.test",
        TRUSTED_PROXIES="",
        PULSE_TRUSTED_HOSTS="pulse.test,metrics.internal",
    )
    async with TestClient(app, base_url="http://pulse.test") as c:
        (await c.get("/api/ping")).assert_ok()
        (await c.get("/api/ping", headers={"Host": "metrics.internal"})).assert_ok()
        res = await c.get("/api/ping", headers={"Host": "evil.example"})
        res.assert_status(400)
        assert (
            res.json()["error"]["code"] == "bad_request"
        )  # global-middleware error, same envelope


async def test_startup_error_aggregates_misconfiguration(tmp_path: Path) -> None:
    with pytest.raises(StartupError) as info:
        await _boot(
            tmp_path, CORS_ALLOWED_ORIGINS="*", CORS_ALLOW_CREDENTIALS="true", CACHE_DRIVER="nope"
        )
    assert len(info.value.args) >= 1 and "CACHE_DRIVER" in str(info.value)


# ---------------------------------------------------------------- console / schedule


async def test_commands_create_key_and_rollup(client: TestClient) -> None:
    res = await client.command().run("pulse:create-key", "--name=cli", "--rate=42")
    assert res.exit_code == 0, res.output
    plain = next(line for line in res.output.splitlines() if line.startswith("pk_"))
    (await client.get("/api/me", headers=auth(plain))).assert_ok()
    async with client.app.scope():
        assert (await model.query(ApiKey).where("name", "cli").first()) is not None
    await _ingest(client, plain, "m", [1, 2])
    res = await client.command().run("pulse:rollup", "--minutes=30")
    assert res.exit_code == 0 and "recomputed 1 bucket" in res.output
    assert (await client.command().run("pulse:create-key")).exit_code == 1


async def test_schedule_lists_and_runs_due_tasks(client: TestClient, api_key: str) -> None:
    listing = await client.command().run("schedule:list")
    assert "pulse:rollup-recent" in listing.output and "pulse:prune" in listing.output
    await _ingest(client, api_key, "m", [5])
    ran = await client.command().run("schedule:run")
    assert ran.exit_code == 0, ran.output
    async with client.app.scope():
        assert await db.table("rollups").count() == 1


# ---------------------------------------------------------------- replicas


@pytest.fixture
async def replica_client(tmp_path: Path) -> AsyncIterator[TestClient]:
    path = tmp_path / "replica.db"
    url = f"sqlite+aiosqlite:///{path}"
    app = await _boot(tmp_path, DB_URL=url, DB_READ_URLS=url, DB_STICKY="true")
    async with TestClient(app) as c:
        await app.migrator().run()
        yield c
    await app.close()


async def test_sticky_writes_route_reads_to_primary(replica_client: TestClient) -> None:
    c = replica_client
    stats = c.app.services_of(RoutingStats)
    assert len(c.app.db.read_engines) == 1
    created = await c.post_json("/api/admin/keys", {"name": "sticky"}, headers=auth(ADMIN))
    created.assert_created()
    key = created.json()["key"]
    stats.reset()
    # Fresh request/unit => no pinned writer => reads go to the replica.
    (await c.get("/api/admin/keys", headers=auth(ADMIN))).assert_ok()
    assert stats.snapshot()["replica_reads"] >= 1 and stats.snapshot()["primary_reads"] == 0
    # A write inside the unit pins subsequent reads in that unit to the primary.
    stats.reset()
    created = await c.post_json("/api/admin/keys", {"name": "sticky2"}, headers=auth(ADMIN))
    created.assert_created()
    snap = stats.snapshot()
    assert snap["writes"] >= 1 and snap["primary_reads"] >= 1 and snap["replica_reads"] == 0
    stats.reset()
    (await c.get("/api/me", headers=auth(key))).assert_ok()  # auth lookup is a replica read
    assert stats.snapshot()["replica_reads"] == 1
    body = (await c.get("/api/admin/stats", headers=auth(ADMIN))).json()
    assert body["replicas"] == 1 and "writes" in body["routing"]
