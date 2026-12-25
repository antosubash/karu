"""Feature tests for the heartbeat."""

from __future__ import annotations

from karu.testing import TestClient


async def test_answers_with_the_status(client: TestClient) -> None:
    (await client.get("/api/ping")).assert_ok().assert_json({"status": "ok", "framework": "karu"})
