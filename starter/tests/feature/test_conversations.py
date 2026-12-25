"""Feature tests for conversations of the chat page."""

from __future__ import annotations

from karu.testing import TestClient


async def test_starts_a_new_conversation(client: TestClient) -> None:
    async with client.refresh_database():
        first = (
            (await client.inertia().get("/chat")).assert_inertia("Chat").page["props"]["chat_id"]
        )
        with client.without_csrf():
            (await client.post("/conversations")).assert_redirect("/chat")
        assert (await client.inertia().get("/chat")).assert_inertia("Chat").page["props"][
            "chat_id"
        ] != first


async def test_needs_a_csrf_token(client: TestClient) -> None:
    (await client.post("/conversations")).assert_status(419)
