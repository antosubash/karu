"""Feature tests for logging in and out."""

from __future__ import annotations

from app.database.factories import UserFactory
from karu import require_app
from karu.testing import TestClient


async def test_logs_in_and_out(client: TestClient) -> None:
    async with client.refresh_database():
        hashed = await require_app().hasher.make("correct horse")
        await UserFactory().create(email="ada@example.com", password=hashed)
        with client.without_csrf():
            wrong = await client.post_json(
                "/api/auth/login", {"email": "ada@example.com", "password": "wrong"}
            )
            wrong.assert_unauthorized()
            form = {"email": "ada@example.com", "password": "correct horse"}
            (await client.post_json("/api/auth/login", form)).assert_ok()
            (await client.post("/api/auth/logout")).assert_status(204)
        (await client.get("/api/auth/me")).assert_unauthorized()


async def test_needs_a_csrf_token(client: TestClient) -> None:
    form = {"email": "ada@example.com", "password": "correct horse"}
    (await client.post_json("/api/auth/login", form)).assert_status(419)
