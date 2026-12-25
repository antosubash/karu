"""Feature tests for the notes page."""

from __future__ import annotations

from app.database.factories import NoteFactory
from karu.testing import TestClient


async def test_lists_the_newest_notes_first(client: TestClient) -> None:
    async with client.refresh_database():
        await NoteFactory().create(title="Older")
        await NoteFactory().create(title="Newer")
        page = (await client.get("/notes")).assert_ok().assert_inertia("Notes")
        assert [note["title"] for note in page.props["notes"]] == ["Newer", "Older"]


async def test_saves_a_note_that_has_a_title(client: TestClient) -> None:
    async with client.refresh_database():
        with client.without_csrf():
            refused = await client.post_json("/notes", {"title": " "})
            saved = await client.post("/notes", data={"title": "Hello"})
        refused.assert_validation_errors(["title"])
        saved.assert_status(303)


async def test_needs_a_csrf_token(client: TestClient) -> None:
    (await client.post("/notes", data={"title": "Hello"})).assert_status(419)
