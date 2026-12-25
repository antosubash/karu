"""Feature tests for the chat page."""

from __future__ import annotations

from karu.testing import TestClient


async def test_streams_and_saves_the_answer(client: TestClient) -> None:
    async with client.refresh_database():
        props = (await client.inertia().get("/chat")).assert_inertia("Chat").page["props"]
        message = {"id": "1", "role": "user", "parts": [{"type": "text", "text": "Hi"}]}
        body = {"id": props["chat_id"], "trigger": "submit-message", "messages": [message]}
        with client.fake_ai("Hello there") as fake, client.without_csrf():
            answer = await client.post("/chat", json=body)
        assert '"type":"finish"' in answer.text
        fake.assert_prompted("assistant", "Hi", times=1)
        saved = (await client.inertia().get("/chat")).assert_inertia("Chat").page["props"]
        assert [m["parts"][0]["text"] for m in saved["messages"]] == ["Hi", "Hello there"]


async def test_needs_a_csrf_token(client: TestClient) -> None:
    (await client.post("/chat", json={})).assert_status(419)
