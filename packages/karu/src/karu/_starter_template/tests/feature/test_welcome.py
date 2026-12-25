"""Feature tests for the welcome page of {{app_name}}."""

from __future__ import annotations

from karu.testing import TestClient


async def test_home_renders_welcome_inertia_page(client: TestClient) -> None:
    resp = await client.get("/")
    resp.assert_ok()
    resp.assert_inertia("Welcome").where("auth", {"user": None})
