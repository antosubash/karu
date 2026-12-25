"""Feature tests for signing up."""

from __future__ import annotations

from app.database.factories import UserFactory
from karu.testing import TestClient

FORM = {"name": "Ada", "email": "Ada@Example.com", "password": "correct horse"}


async def test_signing_up_creates_the_account_and_logs_in(client: TestClient) -> None:
    async with client.refresh_database():
        with client.without_csrf():
            created = await client.post_json("/api/auth/register", FORM)
        created.assert_status(201)
        assert created.json()["email"] == "ada@example.com"
        assert "password" not in created.json()
        (await client.get("/api/auth/me")).assert_ok()


async def test_refuses_a_taken_address_and_a_short_password(client: TestClient) -> None:
    async with client.refresh_database():
        await UserFactory().create(email="ada@example.com")
        with client.without_csrf():
            refused = await client.post_json("/api/auth/register", FORM | {"password": "x"})
        refused.assert_validation_errors(["email", "password"])


async def test_needs_a_csrf_token(client: TestClient) -> None:
    (await client.post_json("/api/auth/register", FORM)).assert_status(419)
