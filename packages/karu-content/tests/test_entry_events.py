"""Apps that keep their own copy of entries hear of every change."""

from __future__ import annotations

import hashlib
from pathlib import Path

from content_app import Browser, app_options, create_entry_via_studio, create_user, sign_in
from karu import db

from karu_content import ContentEntry, EntryDeleted, EntryUpdated, sync_markdown_dir


async def test_saving_and_deleting_in_the_studio_are_announced() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        updated: list[EntryUpdated] = []
        deleted: list[EntryDeleted] = []
        client.app.events.listen(EntryUpdated, updated.append)
        client.app.events.listen(EntryDeleted, deleted.append)
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token, title="Old", slug="page")
        form = {"_token": token, "title": "New", "slug": "page"}
        await client.post(f"/content-studio/entries/{entry_id}", data=form)
        blocks = f"/content-studio/entries/{entry_id}/blocks"
        saved = await client.put(blocks, json={"blocks": []}, headers={"x-csrf-token": token})
        saved.assert_ok()
        await client.post(f"/content-studio/entries/{entry_id}/delete", data={"_token": token})

        assert [(event.entry_id, event.title) for event in updated] == [(entry_id, "New")] * 2
        assert [event.slug for event in deleted] == ["page"]


async def test_a_sync_announces_changes_and_pruned_files(tmp_path: Path) -> None:
    article = tmp_path / "articles" / "file.md"
    article.parent.mkdir()
    article.write_text("---\ntitle: One\n---\nText\n", encoding="utf-8")
    async with Browser(app_options()) as client, client.refresh_database():
        updated: list[EntryUpdated] = []
        deleted: list[EntryDeleted] = []
        client.app.events.listen(EntryUpdated, updated.append)
        client.app.events.listen(EntryDeleted, deleted.append)
        async with client.app.scope():
            await sync_markdown_dir(tmp_path)
            article.write_text("---\ntitle: Two\n---\nText\n", encoding="utf-8")
            await sync_markdown_dir(tmp_path)
            article.unlink()
            await sync_markdown_dir(tmp_path, prune=True)

        assert [event.title for event in updated] == ["Two"]
        assert [event.slug for event in deleted] == ["file"]


async def test_an_unchanged_file_with_an_unusable_language_is_reported(tmp_path: Path) -> None:
    article = tmp_path / "articles" / "file.md"
    article.parent.mkdir()
    article.write_text("---\ntitle: One\nlocale: french!\n---\nText\n", encoding="utf-8")
    async with Browser(app_options()) as client, client.refresh_database():
        async with client.app.scope():
            # As 0.0.8 stored it: the hash of this very file, and the language unchecked.
            digest = hashlib.sha256(article.read_bytes()).hexdigest()
            async with db.session() as session:
                session.add(
                    ContentEntry(
                        collection_slug="articles",
                        title="One",
                        slug="file",
                        locale="french!",
                        source_path="articles/file.md",
                        source_hash=digest,
                    )
                )
            report = await sync_markdown_dir(tmp_path)
        assert report.skipped == 0
        assert "invalid locale" in report.errors[0]


async def test_a_sync_that_takes_over_a_studio_entry_announces_it(tmp_path: Path) -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        updated: list[EntryUpdated] = []
        client.app.events.listen(EntryUpdated, updated.append)
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token, title="Studio", slug="lisbon")
        article = tmp_path / "articles" / "lisbon.md"
        article.parent.mkdir()
        article.write_text("---\ntitle: File\n---\nText\n", encoding="utf-8")
        async with client.app.scope():
            await sync_markdown_dir(tmp_path)

        assert [(event.entry_id, event.title) for event in updated] == [(entry_id, "File")]
