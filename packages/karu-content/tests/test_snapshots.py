"""Tests for content snapshots: auto-capture, preview, restore, batch rollback, pruning, and CLI."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from content_app import (
    Browser,
    app_options,
    create_entry_via_studio,
    create_user,
    sample_collections,
    sign_in,
)
from karu import db

from karu_content import (
    ContentEntry,
    ContentPackage,
    ContentSnapshot,
    ContentSnapshotRestored,
    SnapshotRestoreError,
    anyone,
    create_snapshot,
    list_snapshots,
    restore_batch,
    restore_snapshot,
    sync_markdown_dir,
)


async def test_auto_snapshots_on_edit_publish_unpublish_delete_and_restore() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        events: list[ContentSnapshotRestored] = []
        client.app.events.listen(ContentSnapshotRestored, events.append)

        await create_user(client)
        token = await sign_in(client)

        entry_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="articles",
            title="Version One",
            summary="First summary",
            body_markdown="Original markdown body.",
            tags="python, karu",
            publish=False,
        )

        # 1. Edit -> records before_update snapshot
        edit_res = await client.post(
            f"/content-studio/entries/{entry_id}",
            data={
                "_token": token,
                "title": "Version Two",
                "slug": "version-one",
                "summary": "Updated summary",
                "body_format": "markdown",
                "body_markdown": "Second markdown body.",
                "tags": "updated",
            },
        )
        assert edit_res.status_code == 303

        # 2. Publish -> records before_publish snapshot
        pub_res = await client.post(
            f"/content-studio/entries/{entry_id}/publish",
            data={"_token": token},
        )
        assert pub_res.status_code == 303

        # 3. Unpublish -> records before_unpublish snapshot
        unpub_res = await client.post(
            f"/content-studio/entries/{entry_id}/unpublish",
            data={"_token": token},
        )
        assert unpub_res.status_code == 303

        async with client.app.scope():
            snaps = await list_snapshots(entry_id=entry_id)
        reasons = [s.reason for s in snaps]
        assert reasons == ["before_unpublish", "before_publish", "before_update"]
        v1_snap = snaps[-1]
        assert v1_snap.title == "Version One"
        assert v1_snap.body_markdown == "Original markdown body."
        assert set(v1_snap.tags) == {"python", "karu"}

        # 4. Authenticated preview renders the snapshotted content
        preview = await client.get(f"/content-studio/snapshots/{v1_snap.id}/preview")
        preview.assert_ok()
        preview.assert_see("Snapshot preview")
        preview.assert_see("Version One")
        preview.assert_see("Original markdown body.")

        # 5. Snapshots index page lists snapshots
        index_html = await client.get("/content-studio/snapshots")
        index_html.assert_ok()
        index_html.assert_see("Version One")
        index_html.assert_see("Before edit")

        # 6. Restore v1 via HTTP -> takes a before_restore safety backup and restores tags + body
        restore_res = await client.post(
            f"/content-studio/snapshots/{v1_snap.id}/restore",
            data={"_token": token},
        )
        assert restore_res.status_code == 303
        assert len(events) == 1
        assert events[0].snapshot_id == v1_snap.id

        async with client.app.scope(), db.session(read_only=True) as session:
            restored = await session.get(ContentEntry, entry_id)
            assert restored is not None
            assert restored.title == "Version One"
            assert restored.body_markdown == "Original markdown body."
            all_snaps = list((await session.scalars(sa.select(ContentSnapshot))).all())
            assert any(s.reason == "before_restore" for s in all_snaps)

        # 7. Delete entry -> detaches snapshots and records before_delete backup, then recreate!
        del_res = await client.post(
            f"/content-studio/entries/{entry_id}/delete",
            data={"_token": token},
        )
        assert del_res.status_code == 303

        async with client.app.scope(), db.session(read_only=True) as session:
            assert await session.get(ContentEntry, entry_id) is None
            del_snap = (
                await session.scalars(
                    sa.select(ContentSnapshot).where(ContentSnapshot.reason == "before_delete")
                )
            ).one()
            assert del_snap.entry_id is None
            del_snap_id = del_snap.id

        async with client.app.scope():
            recreated, safety = await restore_snapshot(del_snap_id)
        assert safety is None
        assert recreated.title == "Version One"
        assert recreated.slug == "version-one"


async def test_visual_blocks_history_tab_json_endpoints_and_restore() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        entry_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="news",
            title="Visual News",
            body_format="blocks",
            publish=True,
        )

        # Visual editor HTML includes History tab snapshot URLs
        editor = await client.get(f"/content-studio/entries/{entry_id}/blocks")
        editor.assert_ok()
        assert f"/content-studio/snapshots?entry_id={entry_id}" in editor.text
        assert f"/content-studio/entries/{entry_id}/snapshots" in editor.text

        # Save initial blocks (records before_update of empty entry)
        blocks_v1 = [
            {
                "id": "h1",
                "type": "hero",
                "props": {"heading": "Hero V1", "body": "First visual revision."},
                "slots": {},
            }
        ]
        save1 = await client.put(
            f"/content-studio/entries/{entry_id}/blocks",
            headers={"X-CSRF-Token": token, "Accept": "application/json"},
            json={"blocks": blocks_v1},
        )
        assert save1.status_code == 200

        # Take manual snapshot via JSON (as Page Builder History tab does)
        snap_res = await client.post(
            f"/content-studio/entries/{entry_id}/snapshots",
            headers={"X-CSRF-Token": token, "Accept": "application/json"},
            json={"note": "Good hero version"},
        )
        assert snap_res.status_code == 201
        snap_id = snap_res.json()["snapshot"]["id"]

        # Overwrite with v2 blocks
        blocks_v2 = [
            {
                "id": "h2",
                "type": "hero",
                "props": {"heading": "Hero V2", "body": "Broken edit."},
                "slots": {},
            }
        ]
        save2 = await client.put(
            f"/content-studio/entries/{entry_id}/blocks",
            headers={"X-CSRF-Token": token, "Accept": "application/json"},
            json={"blocks": blocks_v2},
        )
        assert save2.status_code == 200

        # History tab JSON listing returns snapshots with restore_url & preview_url
        hist = await client.get(
            f"/content-studio/snapshots?entry_id={entry_id}",
            headers={"Accept": "application/json"},
        )
        assert hist.status_code == 200
        snaps_json = hist.json()["snapshots"]
        assert any(s["id"] == snap_id and s["note"] == "Good hero version" for s in snaps_json)

        # Restore v1 via JSON -> returns rendered canvas HTML and restored blocks
        restore_json = await client.post(
            f"/content-studio/snapshots/{snap_id}/restore",
            headers={"X-CSRF-Token": token, "Accept": "application/json"},
        )
        assert restore_json.status_code == 200
        payload = restore_json.json()
        assert payload["blocks"][0]["props"]["heading"] == "Hero V1"
        assert "Hero V1" in payload["html"]
        assert payload["safety_snapshot_id"] is not None

        # Public page reflects restored blocks (cache invalidated)
        (await client.get("/news/visual-news")).assert_ok().assert_see("Hero V1")


async def test_markdown_sync_creates_before_sync_batch_and_supports_batch_rollback(
    tmp_path: Path,
) -> None:
    articles_dir = tmp_path / "articles"
    articles_dir.mkdir()
    f1 = articles_dir / "one.md"
    f2 = articles_dir / "two.md"
    f1.write_text("---\ntitle: One Original\nstatus: published\n---\n\nBody one.", encoding="utf-8")
    f2.write_text("---\ntitle: Two Original\nstatus: published\n---\n\nBody two.", encoding="utf-8")

    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        async with client.app.scope():
            r1 = await sync_markdown_dir()
        assert r1.created == 2
        assert r1.batch_id is None  # no existing entries were overwritten

        # Modify f1 and delete f2, then sync with prune=True -> creates a before_sync batch
        f1.write_text(
            "---\ntitle: One Changed\nstatus: published\n---\n\nNew body.", encoding="utf-8"
        )
        f2.unlink()
        async with client.app.scope():
            r2 = await sync_markdown_dir(prune=True)
        assert r2.updated == 1
        assert r2.pruned == 1
        assert r2.batch_id is not None

        (await client.get("/articles/one")).assert_ok().assert_see("One Changed")
        (await client.get("/articles/two")).assert_not_found()

        # Roll back the entire sync batch -> restores f1's original title AND recreates pruned f2!
        async with client.app.scope():
            report = await restore_batch(r2.batch_id)
        assert set(report.restored) == {"articles/one", "articles/two"}

        (await client.get("/articles/one")).assert_ok().assert_see("One Original")
        (await client.get("/articles/two")).assert_ok().assert_see("Two Original")


async def test_snapshot_pruning_and_cli_commands() -> None:
    pkg = ContentPackage(
        can_edit=anyone,
        collections=sample_collections(),
        max_snapshots_per_entry=3,
        subscribe_throttle=None,
    )
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(
            client,
            token,
            collection_slug="articles",
            title="Prune Me",
            body_markdown="v0",
            publish=True,
        )

        async with client.app.scope():
            for i in range(5):
                await create_snapshot(entry_id, note=f"snap-{i}")
            kept = await list_snapshots(entry_id=entry_id)
        assert len(kept) == 3
        assert [s.note for s in kept] == ["snap-4", "snap-3", "snap-2"]

        # CLI content:snapshot, content:snapshots, content:rollback
        snap_cli = await client.command().run(
            "content:snapshot", "articles/prune-me", "--note", "cli-one"
        )
        assert snap_cli.exit_code == 0
        assert "Saved snapshot #" in snap_cli.output

        all_cli = await client.command().run("content:snapshot", "--note", "cli-all")
        assert all_cli.exit_code == 0
        assert "Saved 1 snapshot(s) under batch" in all_cli.output

        list_cli = await client.command().run("content:snapshots", "--collection", "articles")
        assert list_cli.exit_code == 0
        assert "articles/prune-me" in list_cli.output

        # Edit entry then roll back via CLI using the snapshot ID
        async with client.app.scope():
            latest = (await list_snapshots(entry_id=entry_id))[0]
        await client.post(
            f"/content-studio/entries/{entry_id}",
            data={
                "_token": token,
                "title": "Changed Title",
                "slug": "prune-me",
                "body_format": "markdown",
                "body_markdown": "changed",
            },
        )
        rb_cli = await client.command().run("content:rollback", str(latest.id))
        assert rb_cli.exit_code == 0
        (await client.get("/articles/prune-me")).assert_ok().assert_see("Prune Me")


async def test_restore_snapshot_raises_on_slug_collision() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)

        e1_id = await create_entry_via_studio(
            client, token, collection_slug="articles", title="Alpha", slug="alpha"
        )
        # Rename e1 to beta (auto-snapshots alpha)
        await client.post(
            f"/content-studio/entries/{e1_id}",
            data={
                "_token": token,
                "title": "Beta",
                "slug": "beta",
                "body_format": "markdown",
                "body_markdown": "beta",
            },
        )
        # Create a different entry taking slug "alpha"
        await create_entry_via_studio(
            client, token, collection_slug="articles", title="New Alpha", slug="alpha"
        )
        async with client.app.scope():
            alpha_snap = (await list_snapshots(entry_id=e1_id))[0]
            with pytest.raises(SnapshotRestoreError, match="already uses its slug"):
                await restore_snapshot(alpha_snap.id)


async def test_restoring_a_draft_copy_never_takes_a_live_entry_offline() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        entry_id = await create_entry_via_studio(
            client, token, title="Guide", body_markdown="First text.", publish=False
        )
        publish = f"/content-studio/entries/{entry_id}/publish"
        (await client.post(publish, data={"_token": token})).assert_status(303)
        async with client.app.scope(), db.session() as session:
            draft_copy = (await session.scalars(sa.select(ContentSnapshot))).one()
        assert draft_copy.status == "draft"
        listed = await client.get("/content-studio/snapshots")
        listed.assert_see('data-confirm="Restore this snapshot?')

        restored = await client.post(
            f"/content-studio/snapshots/{draft_copy.id}/restore", data={"_token": token}
        )
        restored.assert_status(303)
        (await client.get("/articles/guide")).assert_ok().assert_see("First text.")
        edit = await client.get(f"/content-studio/entries/{entry_id}/edit")
        edit.assert_see("readers see this version now")
