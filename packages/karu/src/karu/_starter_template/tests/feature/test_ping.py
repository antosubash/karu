"""Feature tests for the heartbeat."""

from __future__ import annotations

from karu.testing import TestClient


async def test_ping_returns_ok(client: TestClient) -> None:
    resp = await client.get("/api/ping")
    resp.assert_ok().assert_json({"status": "ok", "framework": "karu"})
