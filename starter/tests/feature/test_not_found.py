"""Feature tests for unknown addresses."""

from __future__ import annotations

from karu.testing import TestClient


async def test_a_page_gets_the_error_component(client: TestClient) -> None:
    missing = await client.get("/does-not-exist")
    missing.assert_status(404)
    missing.assert_inertia("Error").where("status", 404)


async def test_the_api_answers_in_json(client: TestClient) -> None:
    missing = await client.get("/api/does-not-exist", headers={"Accept": "text/html"})
    missing.assert_status(404)
    assert "application/json" in missing.headers["content-type"]
