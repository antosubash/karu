"""Feature tests for the signed-in user."""

from __future__ import annotations

from app.database.factories import UserFactory
from karu.testing import TestClient


async def test_returns_the_user_without_secrets(client: TestClient) -> None:
    async with client.refresh_database():
        client.acting_as(await UserFactory().create(email="ada@example.com"))
        me = (await client.get("/api/auth/me")).assert_ok().json()
        assert me["email"] == "ada@example.com"
        assert "password" not in me


async def test_refuses_a_guest(client: TestClient) -> None:
    (await client.get("/api/auth/me")).assert_unauthorized()
