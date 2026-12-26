"""Tests for collections, custom fields, inline Page Builder blocks, feeds, and scheduling."""

from __future__ import annotations

from datetime import timedelta
from xml.etree import ElementTree as ET

from content_app import (
    Browser,
    app_options,
    create_entry_via_studio,
    create_user,
    csrf_from,
    sign_in,
)
from karu import dates, db
from karu_pages import render_blocks

from karu_content import ContentEntry, run_scheduled_publications


async def test_multi_collection_crud_custom_fields_tags_search_and_feeds() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        # Create a Markdown article
        await create_entry_via_studio(
            client,
            token,
            collection_slug="articles",
            title="Async Python with Karu",
            summary="Deep dive into Karu's ContextVar scope.",
            body_markdown=(
                "## Architecture\n\nSafe `code` and **bold** text.\n\n"
                "<script>alert(1)</script>\n[bad](javascript:alert(1))"
            ),
            tags="Python, Karu",
            publish=True,
        )

        # Create an asset entry with custom typed fields
        await create_entry_via_studio(
            client,
            token,
            collection_slug="assets",
            title="Karu Icon Pack",
            summary="120 SVG icons",
            body_markdown="Ready to drop into Jinja2 templates.",
            tags="Design",
            publish=True,
            extra={
                "field_download_url": "https://example.com/icons.zip",
                "field_file_size": "2.4 MB",
                "field_license": "mit",
            },
        )

        # Public collection listings are isolated by collection
        articles_res = await client.get("/articles")
        articles_res.assert_ok()
        articles_res.assert_see("Async Python with Karu")
        articles_res.assert_dont_see("Karu Icon Pack")

        assets_res = await client.get("/assets")
        assets_res.assert_ok()
        assets_res.assert_see("Karu Icon Pack")
        assets_res.assert_see("2.4 MB")
        assets_res.assert_dont_see("Async Python with Karu")

        # Tag filter and search
        (await client.get("/articles?tag=python")).assert_ok().assert_see("Async Python with Karu")
        (await client.get("/articles?q=ContextVar")).assert_ok().assert_see(
            "Async Python with Karu"
        )
        (await client.get("/articles?q=nonexistent")).assert_ok().assert_see(
            "No published entries found."
        )

        # Entry detail escapes XSS and blocks javascript: URLs
        detail = await client.get("/articles/async-python-with-karu")
        detail.assert_ok()
        detail.assert_see("<h2>Architecture</h2>")
        detail.assert_see("<strong>bold</strong>")
        detail.assert_dont_see("<script>alert(1)</script>")
        detail.assert_dont_see("javascript:alert(1)")

        # Custom fields render on asset detail page
        asset_detail = await client.get("/assets/karu-icon-pack")
        asset_detail.assert_ok()
        asset_detail.assert_see("https://example.com/icons.zip")
        asset_detail.assert_see("MIT")

        # RSS 2.0 and Atom 1.0 feeds are valid XML
        rss = await client.get("/articles/rss.xml")
        rss.assert_ok()
        assert "application/rss+xml" in rss.headers["content-type"]
        rss_root = ET.fromstring(rss.text)  # noqa: S314
        assert rss_root.tag == "rss"
        assert "Async Python with Karu" in rss.text

        atom = await client.get("/articles/atom.xml")
        atom.assert_ok()
        assert "application/atom+xml" in atom.headers["content-type"]
        atom_root = ET.fromstring(atom.text)  # noqa: S314
        assert atom_root.tag.endswith("feed")
        assert "Async Python with Karu" in atom.text


async def test_visual_page_builder_blocks_inline_on_entry_and_pages_components() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        # Create a news entry in visual Page Builder format
        entry_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="news",
            title="Karu 0.0.5 Launch",
            body_format="blocks",
            publish=True,
        )

        # Visual studio editor loads cleanly and never renders karu-pages delete-page form
        editor_res = await client.get(f"/content-studio/entries/{entry_id}/blocks")
        editor_res.assert_ok()
        editor_res.assert_dont_see("kp-delete-page-form")

        # Malformed JSON returns 400 instead of 500
        bad_json = await client.put(
            f"/content-studio/entries/{entry_id}/blocks",
            headers={"X-CSRF-Token": token, "Content-Type": "application/json"},
            content=b"{not-json",
        )
        assert bad_json.status_code == 400

        # Save inline Page Builder blocks via PUT and verify full editor.js contract fields
        save_res = await client.put(
            f"/content-studio/entries/{entry_id}/blocks",
            headers={"X-CSRF-Token": token},
            json={
                "blocks": [
                    {
                        "id": "b1",
                        "type": "heading",
                        "props": {"text": "Welcome to 0.0.5", "level": "h2"},
                        "slots": {},
                    },
                    {
                        "id": "b2",
                        "type": "text",
                        "props": {"body": "Built visually with karu-pages blocks."},
                        "slots": {},
                    },
                ]
            },
        )
        save_res.assert_ok()
        saved_payload = save_res.json()
        assert saved_payload["title"] == "Karu 0.0.5 Launch"
        assert saved_payload["slug"] == "karu-0-0-5-launch"
        assert saved_payload["is_published"] is True

        # Invalid block type is rejected with 422
        bad_res = await client.put(
            f"/content-studio/entries/{entry_id}/blocks",
            headers={"X-CSRF-Token": token},
            json={"blocks": [{"id": "b9", "type": "nonexistent-widget", "props": {}}]},
        )
        assert bad_res.status_code == 422

        # Clearing Markdown body via form update saves empty string, never literal "None"
        clear_res = await client.post(
            f"/content-studio/entries/{entry_id}",
            data={
                "_token": token,
                "title": "Karu 0.0.5 Launch",
                "slug": "karu-0-0-5-launch",
                "body_format": "blocks",
                "body_markdown": "",
            },
        )
        assert clear_res.status_code == 303
        async with client.app.scope(), db.session(read_only=True) as session:
            refreshed = await session.get(ContentEntry, entry_id)
            assert refreshed is not None and refreshed.body_markdown == ""

        # Public entry page renders the inline karu-pages blocks
        pub = await client.get("/news/karu-0-0-5-launch")
        pub.assert_ok()
        pub.assert_see("Welcome to 0.0.5")
        pub.assert_see("Built visually with karu-pages blocks.")

        # karu-pages automatically has content-feed & newsletter-signup components
        async with client.app.scope():
            rendered = str(
                await render_blocks(
                    [
                        {
                            "id": "cf1",
                            "type": "content-feed",
                            "props": {"heading": "Latest News", "collection": "news", "limit": 5},
                            "slots": {},
                        },
                        {
                            "id": "nl1",
                            "type": "newsletter-signup",
                            "props": {"heading": "Join the list"},
                            "slots": {},
                        },
                    ],
                    editing=False,
                )
            )
        assert "Latest News" in rendered
        assert "Karu 0.0.5 Launch" in rendered
        assert "Join the list" in rendered
        assert "/newsletter/subscribe" in rendered


async def test_scheduled_publishing_promotes_due_entries() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        future = (dates.now() + timedelta(hours=2)).isoformat()
        entry_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="news",
            title="Scheduled Release",
            publish=False,
            extra={"publish_at": future},
        )

        # Not public yet
        (await client.get("/news/scheduled-release")).assert_not_found()

        # Travel forward 3 hours and run scheduled publications
        client.travel(timedelta(hours=3))
        async with client.app.scope():
            report = await run_scheduled_publications()
        assert report.published == ("news/scheduled-release",)

        (await client.get("/news/scheduled-release")).assert_ok().assert_see("Scheduled Release")
        async with client.app.scope(), db.session(read_only=True) as session:
            row = await session.get(ContentEntry, entry_id)
            assert row is not None and row.status == "published" and row.publish_at is None


async def test_asset_custom_field_validation_errors() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        # Missing required download_url and invalid select choice
        resp = await client.post(
            "/content-studio/entries",
            data={
                "_token": token,
                "collection_slug": "assets",
                "title": "Broken Asset",
                "field_download_url": "javascript:evil()",
                "field_license": "proprietary",
            },
        )
        assert resp.status_code == 422
        assert "must be a valid URL" in resp.text
        assert "invalid choice" in resp.text

        # Unauthenticated users cannot access studio
        logout = await client.post("/content-studio/logout", data={"_token": token})
        logout.assert_redirect("/content-studio/login")
        (await client.get("/content-studio")).assert_redirect("/content-studio/login")
        assert csrf_from((await client.get("/content-studio/login")).text)


async def test_studio_forms_preserve_submitted_input_on_422() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        # Create entry 422 preserves title and markdown body
        bad_create = await client.post(
            "/content-studio/entries",
            data={
                "_token": token,
                "collection_slug": "assets",
                "title": "Unsaved Draft Asset",
                "slug": "unsaved-draft-asset",
                "body_markdown": "Important unsaved paragraph.",
                "field_download_url": "javascript:evil()",
            },
        )
        assert bad_create.status_code == 422
        assert "Unsaved Draft Asset" in bad_create.text
        assert "Important unsaved paragraph." in bad_create.text

        # Update existing entry 422 preserves edited title and markdown body
        entry_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="articles",
            title="Original Title",
            body_markdown="Original body.",
        )
        bad_update = await client.post(
            f"/content-studio/entries/{entry_id}",
            data={
                "_token": token,
                "title": "Edited But Unsaved Title",
                "slug": "!!!",
                "body_markdown": "Edited unsaved markdown.",
            },
        )
        assert bad_update.status_code == 422
        assert "Edited But Unsaved Title" in bad_update.text
        assert "Edited unsaved markdown." in bad_update.text

        # Create newsletter issue 422 preserves body_markdown
        bad_issue = await client.post(
            "/content-studio/issues",
            data={
                "_token": token,
                "subject": "",
                "body_markdown": "Unsaved newsletter draft body.",
            },
        )
        assert bad_issue.status_code == 422
        assert "Unsaved newsletter draft body." in bad_issue.text
