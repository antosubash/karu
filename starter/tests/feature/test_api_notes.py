"""Feature tests for the notes API."""

from __future__ import annotations

from app.database.factories import NoteFactory
from karu import db
from karu.testing import TestClient


async def test_lists_and_shows_notes(client: TestClient) -> None:
    async with client.refresh_database():
        note = await NoteFactory().create(title="Hello")
        listed = (await client.get("/api/notes?per_page=1")).assert_ok().json()
        assert [item["title"] for item in listed["items"]] == ["Hello"]
        assert (await client.get(f"/api/notes/{note.id}")).json()["title"] == "Hello"
        (await client.get(f"/api/notes/{note.id + 1}")).assert_status(404)


async def test_creates_a_note_that_has_a_title(client: TestClient) -> None:
    async with client.refresh_database():
        (await client.post_json("/api/notes", {"title": ""})).assert_validation_errors(["title"])
        created = await client.post_json("/api/notes", {"title": "Hello", "body": "World"})
        created.assert_status(201)
        assert created.json()["body"] == "World"


async def test_lists_a_note_that_has_no_timestamps(client: TestClient) -> None:
    async with client.refresh_database():
        await db.table("notes").insert({"title": "Imported"})
        listed = (await client.get("/api/notes")).assert_ok().json()
        assert listed["items"][0]["created_at"] is None
        (await client.get("/notes")).assert_ok()


async def test_refuses_an_endless_body(client: TestClient) -> None:
    form = {"title": "Hello", "body": "x" * 10_001}
    (await client.post_json("/api/notes", form)).assert_validation_errors(["body"])
