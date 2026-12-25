"""Feature tests for the welcome page."""

from __future__ import annotations

from karu import __version__
from karu.testing import TestClient


async def test_names_the_app_and_its_version(client: TestClient) -> None:
    page = (await client.get("/")).assert_ok().assert_inertia("Welcome")
    page.where("app_env", "testing").where("app_name", "Karu").where("version", __version__)
