"""Feature tests for the language switcher."""

from __future__ import annotations

from karu.testing import TestClient


async def test_remembers_a_known_language(client: TestClient) -> None:
    async with client.refresh_database():
        with client.without_csrf():
            await client.post("/locale", data={"locale": "es"})
        page = (await client.get("/")).assert_inertia("Welcome")
        page.where("i18n.locale", "es")


async def test_ignores_an_unknown_language(client: TestClient) -> None:
    async with client.refresh_database():
        with client.without_csrf():
            await client.post("/locale", data={"locale": "xx"})
        (await client.get("/")).assert_inertia("Welcome").where("i18n.locale", "en")


async def test_needs_a_csrf_token(client: TestClient) -> None:
    (await client.post("/locale", data={"locale": "es"})).assert_status(419)
