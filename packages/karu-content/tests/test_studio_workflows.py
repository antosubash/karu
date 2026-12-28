"""End-to-end HTTP tests for Content Studio CRUD, filtering, snapshots, and newsletter workflows."""

from __future__ import annotations

import json
from datetime import timedelta

import sqlalchemy as sa
from content_app import (
    Browser,
    app_options,
    create_entry_via_studio,
    create_user,
    csrf_from,
    sign_in,
)
from karu import dates, db

from karu_content import (
    ContentEntry,
    ContentPackage,
    ContentTag,
    NewsletterIssue,
    Subscriber,
    anyone,
)
from karu_content.models import ContentSnapshot


async def test_studio_tags_crud_validation_and_404() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        idx = await client.get("/content-studio/tags")
        idx.assert_ok()

        # Empty name -> 422
        bad = await client.post("/content-studio/tags", data={"_token": token, "name": "   "})
        assert bad.status_code == 422

        # Create tag
        created = await client.post(
            "/content-studio/tags",
            data={"_token": token, "name": "Release Notes", "description": "Product updates"},
        )
        assert created.status_code == 303
        assert created.headers["location"] == "/content-studio/tags"

        # Duplicate slug is idempotent (no 500, no duplicate row)
        dup = await client.post(
            "/content-studio/tags",
            data={"_token": token, "name": "Release Notes", "description": "Again"},
        )
        assert dup.status_code == 303

        async with client.app.scope(), db.session(read_only=True) as session:
            tags = list((await session.scalars(sa.select(ContentTag))).all())
            assert len(tags) == 1
            tag_id = tags[0].id
            assert tags[0].slug == "release-notes"

        idx2 = await client.get("/content-studio/tags")
        idx2.assert_ok()
        assert "Release Notes" in idx2.text

        # Delete tag
        deleted = await client.post(f"/content-studio/tags/{tag_id}/delete", data={"_token": token})
        assert deleted.status_code == 303

        # Deleting again -> 404
        missing = await client.post(f"/content-studio/tags/{tag_id}/delete", data={"_token": token})
        assert missing.status_code == 404


async def test_studio_entries_filtering_literal_search_validation_and_publications_json() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        # GET /entries/new renders create form
        new_form = await client.get("/content-studio/entries/new?collection=articles")
        new_form.assert_ok()

        # Create published, draft, and scheduled entries
        pub_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="articles",
            title="100% Pure Python",
            slug="pure-python",
            publish=True,
        )
        draft_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="news",
            title="Plain Draft Note",
            slug="plain-draft",
            publish=False,
        )
        future = (dates.now() + timedelta(days=2)).isoformat()
        sched_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="articles",
            title="Scheduled Launch",
            slug="scheduled-launch",
            publish=False,
            extra={"publish_at": future},
        )

        # Filter by collection and status
        by_col = await client.get("/content-studio?collection=news")
        by_col.assert_ok()
        assert "Plain Draft Note" in by_col.text
        assert "100% Pure Python" not in by_col.text

        by_pub = await client.get("/content-studio?status=published")
        by_pub.assert_ok()
        assert "Back to site" in by_pub.text
        assert "?collection=articles&amp;status=published" in by_pub.text
        assert "100% Pure Python" in by_pub.text
        assert "Plain Draft Note" not in by_pub.text

        by_sched = await client.get("/content-studio?status=scheduled")
        by_sched.assert_ok()
        assert "Scheduled Launch" in by_sched.text
        assert "Plain Draft Note" not in by_sched.text

        by_draft = await client.get("/content-studio?status=draft")
        by_draft.assert_ok()
        assert "Plain Draft Note" in by_draft.text
        assert "Scheduled Launch" not in by_draft.text

        # Search treats '%' literally (does not act as wildcard matching all entries)
        pct_search = await client.get("/content-studio?q=100%25")
        pct_search.assert_ok()
        assert "100% Pure Python" in pct_search.text
        assert "Plain Draft Note" not in pct_search.text
        underscore = await client.get("/content-studio?q=P_re")
        assert "100% Pure Python" not in underscore.text

        # Duplicate slug on create -> 422
        dup_create = await client.post(
            "/content-studio/entries",
            data={
                "_token": token,
                "collection_slug": "articles",
                "title": "Duplicate",
                "slug": "pure-python",
                "body_format": "bogus-format",
            },
        )
        assert dup_create.status_code == 422

        # Empty title / slug -> 422
        empty_create = await client.post(
            "/content-studio/entries",
            data={"_token": token, "collection_slug": "articles", "title": "", "slug": "!!!"},
        )
        assert empty_create.status_code == 422

        # Duplicate slug on update -> 422
        dup_update = await client.post(
            f"/content-studio/entries/{sched_id}",
            data={
                "_token": token,
                "title": "Scheduled Launch",
                "slug": "pure-python",
                "body_format": "invalid",
            },
        )
        assert dup_update.status_code == 422

        # Missing entry edit / update / delete -> 404
        assert (await client.get("/content-studio/entries/999999/edit")).status_code == 404
        assert (
            await client.post(
                "/content-studio/entries/999999",
                data={"_token": token, "title": "Nope", "slug": "nope"},
            )
        ).status_code == 404
        assert (
            await client.post("/content-studio/entries/999999/delete", data={"_token": token})
        ).status_code == 404

        # Publish / unpublish JSON responses and 404s
        json_headers = {"accept": "application/json", "x-csrf-token": token}
        pub_json = await client.post(
            f"/content-studio/entries/{draft_id}/publish", headers=json_headers
        )
        pub_json.assert_ok()
        assert pub_json.json()["is_published"] is True

        unpub_json = await client.post(
            f"/content-studio/entries/{pub_id}/unpublish", headers=json_headers
        )
        unpub_json.assert_ok()
        assert unpub_json.json()["is_published"] is False

        assert (
            await client.post("/content-studio/entries/999999/publish", headers=json_headers)
        ).status_code == 404
        assert (
            await client.post("/content-studio/entries/999999/unpublish", headers=json_headers)
        ).status_code == 404


async def test_studio_issues_crud_and_dispatch_error_paths() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        # Index and create form
        assert (await client.get("/content-studio/issues")).status_code == 200
        assert (await client.get("/content-studio/issues/new")).status_code == 200

        # Empty subject -> 422
        bad = await client.post(
            "/content-studio/issues",
            data={"_token": token, "subject": "", "body_markdown": "Hello"},
        )
        assert bad.status_code == 422

        # Create draft issue
        created = await client.post(
            "/content-studio/issues",
            data={
                "_token": token,
                "subject": "Weekly Digest #1",
                "preview_text": "Top picks",
                "body_markdown": "Hello **subscribers**.",
            },
        )
        assert created.status_code == 303
        edit_url = created.headers["location"]
        issue_id = int(edit_url.rstrip("/").split("/")[-2])

        # Edit and preview pages
        edit_page = await client.get(edit_url)
        edit_page.assert_ok()
        assert "Weekly Digest #1" in edit_page.text

        show_page = await client.get(f"/content-studio/issues/{issue_id}")
        show_page.assert_ok()
        assert "<strong>subscribers</strong>" in show_page.text

        # Update with empty subject -> 422
        bad_upd = await client.post(
            f"/content-studio/issues/{issue_id}",
            data={"_token": token, "subject": "   ", "body_markdown": "Updated"},
        )
        assert bad_upd.status_code == 422

        # Valid update
        upd = await client.post(
            f"/content-studio/issues/{issue_id}",
            data={
                "_token": token,
                "subject": "Weekly Digest #1 (Updated)",
                "preview_text": "Better picks",
                "body_markdown": "Updated body.",
            },
        )
        assert upd.status_code == 303

        # Mark as sent; updates leave sent issues unchanged and re-send redirects cleanly
        async with client.app.scope(), db.session() as session:
            issue = await session.get(NewsletterIssue, issue_id)
            assert issue is not None
            issue.status = "sent"

        ignored = await client.post(
            f"/content-studio/issues/{issue_id}",
            data={"_token": token, "subject": "Tampered", "body_markdown": "No"},
        )
        assert ignored.status_code == 303
        async with client.app.scope(), db.session(read_only=True) as session:
            issue = await session.get(NewsletterIssue, issue_id)
            assert issue is not None
            assert issue.subject == "Weekly Digest #1 (Updated)"

        # Dispatching already-sent issue catches ValueError and redirects cleanly
        resend = await client.post(
            f"/content-studio/issues/{issue_id}/send", data={"_token": token}
        )
        assert resend.status_code == 303

        # Dispatching missing issue -> 404
        assert (
            await client.post("/content-studio/issues/999999/send", data={"_token": token})
        ).status_code == 404

        # Index lists issue, then delete it
        listed = await client.get("/content-studio/issues")
        listed.assert_ok()
        assert "Weekly Digest #1 (Updated)" in listed.text

        deleted = await client.post(
            f"/content-studio/issues/{issue_id}/delete", data={"_token": token}
        )
        assert deleted.status_code == 303

        # 404s on missing issue
        assert (await client.get(f"/content-studio/issues/{issue_id}")).status_code == 404
        assert (await client.get(f"/content-studio/issues/{issue_id}/edit")).status_code == 404
        assert (
            await client.post(
                f"/content-studio/issues/{issue_id}",
                data={"_token": token, "subject": "Gone"},
            )
        ).status_code == 404
        assert (
            await client.post(f"/content-studio/issues/{issue_id}/delete", data={"_token": token})
        ).status_code == 404


async def test_studio_subscribers_crud_filters_literal_search_and_csv_formula_escaping() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        # Invalid email -> 422
        bad = await client.post(
            "/content-studio/subscribers",
            data={"_token": token, "email": "not-an-email", "name": "Bad"},
        )
        assert bad.status_code == 422

        # Add confirmed subscriber via studio
        ok = await client.post(
            "/content-studio/subscribers",
            data={"_token": token, "email": "alice@example.com", "name": "=CMD|'/C calc'!A0"},
        )
        assert ok.status_code == 303

        # Seed a pending subscriber with % in name and an unsubscribed one
        async with client.app.scope(), db.session() as session:
            session.add(Subscriber(email="bob@example.com", name="100% Reader", status="pending"))
            session.add(Subscriber(email="carol@example.com", name="Carol", status="unsubscribed"))

        # Re-adding existing unsubscribed subscriber via studio re-confirms them
        reconfirm = await client.post(
            "/content-studio/subscribers",
            data={"_token": token, "email": "carol@example.com", "name": "Carol Returned"},
        )
        assert reconfirm.status_code == 303
        async with client.app.scope(), db.session(read_only=True) as session:
            carol = (
                await session.scalars(
                    sa.select(Subscriber).where(Subscriber.email == "carol@example.com")
                )
            ).one()
            assert carol.status == "confirmed"
            assert carol.name == "Carol Returned"
            carol_id = carol.id

        underscore = await client.get("/content-studio/subscribers?q=b_b")
        assert "bob@example.com" not in underscore.text

        # HTML listing with status filter and literal '%' search
        pending_page = await client.get("/content-studio/subscribers?status=pending")
        pending_page.assert_ok()
        assert "bob@example.com" in pending_page.text
        assert "alice@example.com" not in pending_page.text

        pct_page = await client.get("/content-studio/subscribers?q=100%25")
        pct_page.assert_ok()
        assert "bob@example.com" in pct_page.text
        assert "alice@example.com" not in pct_page.text

        # CSV export escapes spreadsheet formula triggers
        csv_resp = await client.get("/content-studio/subscribers?format=csv")
        csv_resp.assert_ok()
        assert "text/csv" in csv_resp.headers["content-type"]
        assert "'=CMD|'/C calc'!A0" in csv_resp.text

        # Delete subscriber + 404 on repeat
        deleted = await client.post(
            f"/content-studio/subscribers/{carol_id}/delete", data={"_token": token}
        )
        assert deleted.status_code == 303
        assert (
            await client.post(
                f"/content-studio/subscribers/{carol_id}/delete", data={"_token": token}
            )
        ).status_code == 404


async def test_studio_snapshots_manual_batch_restore_and_session_logout() -> None:
    pkg = ContentPackage(can_edit=anyone, subscribe_throttle=None)
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        await create_user(client)

        # Bad login credentials -> 422
        login_page = await client.get("/content-studio/login")
        login_page.assert_ok()
        bad_login = await client.post(
            "/content-studio/login",
            data={
                "_token": csrf_from(login_page.text),
                "email": "editor@example.com",
                "password": "wrong-password",
            },
        )
        bad_login.assert_redirect("/content-studio/login")

        token = await sign_in(client)
        # Visiting /login while already signed in redirects to studio index
        already = await client.get("/content-studio/login")
        already.assert_redirect("/content-studio")

        # Manual store_all when there are no entries yet (HTML + JSON)
        json_headers = {"accept": "application/json", "x-csrf-token": token}
        empty_json = await client.post(
            "/content-studio/snapshots", headers=json_headers, content=b"not-json"
        )
        assert empty_json.status_code == 200
        assert empty_json.json()["count"] == 0

        empty_html = await client.post("/content-studio/snapshots", data={"_token": token})
        assert empty_html.status_code == 303

        # Create entry and take manual single-entry snapshot (HTML) and batch snapshot (JSON)
        entry_id = await create_entry_via_studio(
            client, token, title="Original Title", slug="orig", body_markdown="Version 1"
        )
        one_html = await client.post(
            f"/content-studio/entries/{entry_id}/snapshots",
            data={"_token": token, "note": "Before big edit"},
        )
        assert one_html.status_code == 303

        batch_resp = await client.post(
            "/content-studio/snapshots",
            headers=json_headers,
            content=json.dumps({"note": "Release backup", "collection": "articles"}).encode(),
        )
        assert batch_resp.status_code == 201
        batch_id = batch_resp.json()["batch_id"]
        assert batch_id

        # Mutate entry, then test filtered snapshots index (including invalid entry_id)
        await client.post(
            f"/content-studio/entries/{entry_id}",
            data={"_token": token, "title": "Changed Title", "slug": "orig", "body_markdown": "V2"},
        )
        filtered = await client.get(
            f"/content-studio/snapshots?collection=articles&slug=orig&batch={batch_id}&entry_id={entry_id}"
        )
        filtered.assert_ok()
        assert "Release backup" in filtered.text

        bad_eid = await client.get("/content-studio/snapshots?entry_id=not-an-int")
        bad_eid.assert_ok()

        # Missing batch -> 404 (NotFoundError)
        missing_batch_json = await client.post(
            "/content-studio/snapshots/batches/no-such-batch/restore", headers=json_headers
        )
        assert missing_batch_json.status_code == 404

        missing_batch_html = await client.post(
            "/content-studio/snapshots/batches/no-such-batch/restore", data={"_token": token}
        )
        assert missing_batch_html.status_code == 404

        # Batch referencing an unknown collection -> 422 JSON and 303 flash redirect HTML
        async with client.app.scope(), db.session() as session:
            session.add(
                ContentSnapshot(
                    collection_slug="removed-collection",
                    title="Invalid Batch Snap",
                    slug="orig",
                    locale="en",
                    entry_id=None,
                    batch_id="invalid-batch",
                    reason="before_sync",
                )
            )

        unknown_batch_json = await client.post(
            "/content-studio/snapshots/batches/invalid-batch/restore", headers=json_headers
        )
        assert unknown_batch_json.status_code == 422

        unknown_batch_html = await client.post(
            "/content-studio/snapshots/batches/invalid-batch/restore", data={"_token": token}
        )
        assert unknown_batch_html.status_code == 303

        restored_html = await client.post(
            f"/content-studio/snapshots/batches/{batch_id}/restore", data={"_token": token}
        )
        assert restored_html.status_code == 303

        async with client.app.scope(), db.session(read_only=True) as session:
            entry = await session.get(ContentEntry, entry_id)
            assert entry is not None
            assert entry.title == "Original Title"

        restored_json = await client.post(
            f"/content-studio/snapshots/batches/{batch_id}/restore", headers=json_headers
        )
        restored_json.assert_ok()
        assert restored_json.json()["batch_id"] == batch_id

        # Single snapshot restore error path (unknown collection) via HTML and JSON
        async with client.app.scope(), db.session() as session:
            orphan_snap = ContentSnapshot(
                collection_slug="removed-collection",
                title="Invalid Single Snap",
                slug="orig",
                locale="en",
                entry_id=None,
                reason="before_delete",
            )
            session.add(orphan_snap)
            await session.flush()
            orphan_id = orphan_snap.id

        err_json = await client.post(
            f"/content-studio/snapshots/{orphan_id}/restore", headers=json_headers
        )
        assert err_json.status_code == 422

        err_html = await client.post(
            f"/content-studio/snapshots/{orphan_id}/restore", data={"_token": token}
        )
        assert err_html.status_code == 303

        # Snapshot preview 404
        assert (await client.get("/content-studio/snapshots/999999/preview")).status_code == 404

        # Logout clears session so studio redirects back to /login
        out = await client.post("/content-studio/logout", data={"_token": token})
        out.assert_redirect("/content-studio/login")
        after_out = await client.get("/content-studio")
        after_out.assert_redirect("/content-studio/login")
