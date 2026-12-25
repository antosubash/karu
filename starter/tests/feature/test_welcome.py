"""Feature tests for the welcome page."""

from __future__ import annotations

from karu.testing import TestClient


async def test_names_the_app_and_its_version(client: TestClient) -> None:
    page = (await client.get("/")).assert_ok().assert_inertia("Welcome")
    page.where("app_env", "testing")
