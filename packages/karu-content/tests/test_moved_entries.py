"""The old address of an entry that was public leads to the new one."""

from __future__ import annotations

from pathlib import Path

from content_app import Browser, app_options, create_entry_via_studio, create_user, sign_in
from karu import db

from karu_content import ContentEntry, restore_batch, snapshot_all_entries, sync_markdown_dir


async def _rename(
    client: Browser, token: str, entry_id: int, slug: str, locale: str = "en"
) -> None:
    form = {"_token": token, "title": "Guide", "slug": slug, "locale": locale}
    (await client.post(f"/content-studio/entries/{entry_id}", data=form)).assert_status(303)


async def test_every_old_address_of_a_published_entry_redirects() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(client, token, title="Guide", slug="one")
        await _rename(client, token, entry_id, "two")
        await _rename(client, token, entry_id, "three")
        for old in ("one", "two"):
            moved = await client.get(f"/articles/{old}")
            moved.assert_status(301)
            assert moved.headers["location"] == "/articles/three"
            assert moved.headers["cache-control"] == "no-cache"

        await _rename(client, token, entry_id, "one")
        (await client.get("/articles/one")).assert_ok()
        assert (await client.get("/articles/three")).headers["location"] == "/articles/one"

        await _rename(client, token, entry_id, "one", locale="de")
        assert (await client.get("/articles/two")).headers["location"] == "/articles/one?locale=de"

        unpublish = f"/content-studio/entries/{entry_id}/unpublish"
        await client.post(unpublish, data={"_token": token})
        (await client.get("/articles/two")).assert_status(404)


async def test_a_draft_that_was_never_public_leaves_no_redirect() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(
            client, token, title="Guide", slug="secret", publish=False
        )
        await _rename(client, token, entry_id, "public")
        publish = f"/content-studio/entries/{entry_id}/publish"
        await client.post(publish, data={"_token": token})
        (await client.get("/articles/secret")).assert_status(404)


async def test_a_batch_restore_and_a_sync_that_move_an_entry_redirect(tmp_path: Path) -> None:
    article = tmp_path / "articles" / "file.md"
    article.parent.mkdir()
    text = "---\ntitle: Synced\nstatus: published\nslug: {}\n---\nText\n"
    article.write_text(text.format("first"), encoding="utf-8")
    async with Browser(app_options()) as client, client.refresh_database():
        async with client.app.scope():
            await sync_markdown_dir(tmp_path)
            batch_id, _ = await snapshot_all_entries()
            article.write_text(text.format("second"), encoding="utf-8")
            await sync_markdown_dir(tmp_path)
        assert (await client.get("/articles/first")).headers["location"] == "/articles/second"

        async with client.app.scope():
            assert batch_id is not None
            await restore_batch(batch_id)
            async with db.session() as session:
                assert (await session.get_one(ContentEntry, 1)).slug == "first"
        assert (await client.get("/articles/second")).headers["location"] == "/articles/first"
        (await client.get("/articles/first")).assert_ok()


async def test_an_old_address_means_the_default_language_before_another() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        english = await create_entry_via_studio(client, token, title="Guide", slug="guide")
        german = await create_entry_via_studio(
            client, token, title="Fuehrer", slug="guide", extra={"locale": "de"}
        )
        await _rename(client, token, english, "handbook")
        assert (await client.get("/articles/guide")).headers["location"] == "/articles/handbook"
        (await client.get("/articles/guide?locale=de")).assert_ok()

        await _rename(client, token, german, "handbuch", locale="de")
        assert (await client.get("/articles/guide")).headers["location"] == "/articles/handbook"
        moved = await client.get("/articles/guide?locale=de")
        assert moved.headers["location"] == "/articles/handbuch?locale=de"


async def test_a_sync_that_publishes_and_moves_a_draft_leaves_no_redirect(tmp_path: Path) -> None:
    article = tmp_path / "articles" / "file.md"
    article.parent.mkdir()
    text = "---\ntitle: Synced\nstatus: {}\nslug: {}\npublished_at: 2026-01-01\n---\nText\n"
    article.write_text(text.format("draft", "secret"), encoding="utf-8")
    async with Browser(app_options()) as client, client.refresh_database():
        async with client.app.scope():
            await sync_markdown_dir(tmp_path)
            article.write_text(text.format("published", "public"), encoding="utf-8")
            await sync_markdown_dir(tmp_path)
        (await client.get("/articles/public")).assert_ok()
        (await client.get("/articles/secret")).assert_status(404)
