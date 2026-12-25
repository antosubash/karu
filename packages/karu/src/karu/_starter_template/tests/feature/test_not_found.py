"""Feature tests for unknown addresses."""

from __future__ import annotations

from karu.testing import TestClient


async def test_unknown_page_renders_the_error_component(client: TestClient) -> None:
    missing = await client.get("/does-not-exist")
    missing.assert_status(404)
    missing.assert_inertia("Error").where("status", 404).where("auth", {"user": None})
