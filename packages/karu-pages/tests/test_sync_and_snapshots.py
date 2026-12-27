"""Tests for dev-to-prod export/import sync, automatic snapshots, and single/batch rollback."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from karu import App, StartupError, dates, db
from pages_app import Browser, app_options, create_user, sign_in

from karu_pages import (
    BundleError,
    Page,
    PageSnapshot,
    PagesPackage,
    anyone,
    create_snapshot,
    dumps_bundle,
    export_bundle,
    import_bundle,
    list_snapshots,
    restore_batch,
    restore_snapshot,
)
from karu_pages.models import PageRedirect


def _csrf(html: str) -> str:
    for marker in ('name="csrf-token" content="', 'name="_token" value="'):
        if marker in html:
            start = html.index(marker) + len(marker)
            return html[start : html.index('"', start)]
    raise AssertionError("No CSRF token found in response HTML")


async def _seed_page(
    slug: str,
    title: str,
    *,
    status: str = "draft",
    blocks: list[dict[str, Any]] | None = None,
    description: str = "",
) -> Page:
    page = Page(
        title=title,
        slug=slug,
        description=description,
        status=status,
        blocks=blocks or [],
    )
    async with db.session() as session:
        session.add(page)
        await session.flush()
    return page


async def test_dev_to_prod_export_dry_run_import_idempotency_and_batch_rollback() -> None:
    """Exporting from dev and importing into prod auto-snapshots and rolls back cleanly."""
    dev_opts = app_options(PagesPackage(can_edit=anyone))
    prod_opts = app_options(PagesPackage(can_edit=anyone))

    async with (
        Browser(dev_opts) as dev,
        dev.refresh_database(),
        Browser(prod_opts) as prod,
        prod.refresh_database(),
    ):
        async with dev.app.scope():
            await _seed_page(
                "home",
                "Home v2 (Dev)",
                status="published",
                description="Updated marketing copy",
                blocks=[
                    {"id": "b1", "type": "heading", "props": {"text": "New Launch", "level": "h1"}},
                    {
                        "id": "b2",
                        "type": "map",
                        "props": {
                            "heading": "Vienna HQ",
                            "latitude": 48.2082,
                            "longitude": 16.3738,
                        },
                    },
                ],
            )
            await _seed_page(
                "pricing",
                "Pricing",
                status="published",
                blocks=[{"id": "p1", "type": "heading", "props": {"text": "Plans", "level": "h2"}}],
            )
            await _seed_page("internal-draft", "Internal Draft", status="draft")

            dev_bundle = await export_bundle(published_only=True)

        assert dev_bundle["format"] == "karu-pages"
        assert dev_bundle["version"] == 2
        assert [p["slug"] for p in dev_bundle["pages"]] == ["home", "pricing"]
        assert "id" not in dev_bundle["pages"][0]
        assert "author_id" not in dev_bundle["pages"][0]
        raw_json = dumps_bundle(dev_bundle)

        async with prod.app.scope():
            await _seed_page(
                "home",
                "Home v1 (Prod)",
                status="published",
                description="Original prod copy",
                blocks=[
                    {"id": "old1", "type": "heading", "props": {"text": "Old Prod", "level": "h1"}}
                ],
            )

            # 1. Dry-run previews exact diff without mutating DB or taking snapshots
            preview = await import_bundle(raw_json, dry_run=True)
            assert preview.dry_run is True
            assert preview.created == ("pricing",)
            assert preview.updated == ("home",)
            assert preview.snapshots_created == 0
            assert preview.batch_id is None
            assert await list_snapshots() == []

            # 2. Real import updates 'home' (auto-snapshot) and creates 'pricing'
            applied = await import_bundle(raw_json, note="Release v2")
            assert applied.dry_run is False
            assert applied.created == ("pricing",)
            assert applied.updated == ("home",)
            assert applied.snapshots_created == 1
            assert applied.batch_id is not None

            async with db.session(read_only=True) as session:
                home = (await session.scalars(sa.select(Page).where(Page.slug == "home"))).first()
                pricing = (
                    await session.scalars(sa.select(Page).where(Page.slug == "pricing"))
                ).first()
            assert home is not None and home.title == "Home v2 (Dev)"
            assert pricing is not None and pricing.title == "Pricing"

            # 3. Re-importing identical bundle is idempotent (zero updates, zero extra snapshots)
            repeat = await import_bundle(raw_json)
            assert repeat.created == ()
            assert repeat.updated == ()
            assert repeat.unchanged == ("home", "pricing")
            assert repeat.snapshots_created == 0
            assert repeat.batch_id is None

            # 4. Roll back the import batch — restores prod 'home' to v1 & keeps safety backup
            rollback = await restore_batch(applied.batch_id)
            assert rollback.restored == ("home",)
            assert rollback.safety_batch_id is not None

            async with db.session(read_only=True) as session:
                restored_home = (
                    await session.scalars(sa.select(Page).where(Page.slug == "home"))
                ).first()
            assert restored_home is not None
            assert restored_home.title == "Home v1 (Prod)"
            assert restored_home.description == "Original prod copy"
            assert restored_home.blocks[0]["props"]["text"] == "Old Prod"

            # Verify safety snapshot captured v2 before restoring v1
            safety_snaps = await list_snapshots(batch_id=rollback.safety_batch_id)
            assert len(safety_snaps) == 1
            assert safety_snaps[0].reason == "before_restore"
            assert safety_snaps[0].title == "Home v2 (Dev)"


async def test_import_modes_status_policy_and_atomic_validation() -> None:
    """Import respects create_only/update_only/draft policies and rejects bad bundles atomically."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
        client.app.scope(),
    ):
        await _seed_page("existing", "Prod Existing", status="published")

        bundle = {
            "format": "karu-pages",
            "version": 1,
            "pages": [
                {
                    "slug": "existing",
                    "title": "Changed Existing",
                    "status": "published",
                    "blocks": [],
                },
                {
                    "slug": "brand-new",
                    "title": "Brand New",
                    "status": "published",
                    "blocks": [],
                },
            ],
        }

        # create_only skips existing and imports new as draft when status_policy="draft"
        res = await import_bundle(bundle, mode="create_only", status_policy="draft")
        assert res.created == ("brand-new",)
        assert res.skipped == ("existing",)
        assert res.snapshots_created == 0

        async with db.session(read_only=True) as session:
            existing = (
                await session.scalars(sa.select(Page).where(Page.slug == "existing"))
            ).first()
            brand_new = (
                await session.scalars(sa.select(Page).where(Page.slug == "brand-new"))
            ).first()
        assert existing is not None and existing.title == "Prod Existing"
        assert brand_new is not None and brand_new.status == "draft"

        # update_only skips missing slugs
        res_u = await import_bundle(
            {
                "format": "karu-pages",
                "version": 1,
                "pages": [
                    {"slug": "missing-slug", "title": "Nope", "status": "draft", "blocks": []},
                ],
            },
            mode="update_only",
        )
        assert res_u.skipped == ("missing-slug",)
        assert res_u.created == ()

        # Atomic validation: one bad block (javascript: URL) rejects the entire bundle
        bad_bundle = {
            "format": "karu-pages",
            "version": 1,
            "pages": [
                {"slug": "good-page", "title": "Good", "status": "draft", "blocks": []},
                {
                    "slug": "evil-page",
                    "title": "Evil",
                    "status": "draft",
                    "blocks": [
                        {
                            "id": "x1",
                            "type": "cta",
                            "props": {"button_url": "javascript:alert(1)"},
                        }
                    ],
                },
            ],
        }
        with pytest.raises(BundleError) as exc_info:
            await import_bundle(bad_bundle)
        assert any("evil-page" in err for err in exc_info.value.errors)

        # Confirm 'good-page' was NOT written (atomic validation before DB writes)
        async with db.session(read_only=True) as session:
            good = (await session.scalars(sa.select(Page).where(Page.slug == "good-page"))).first()
        assert good is None


async def test_auto_snapshots_on_edit_publish_delete_and_deleted_page_recovery() -> None:
    """Edits, publishes, unpublishes, and deletes snapshot automatically and recover cleanly."""
    pkg = PagesPackage(can_edit=anyone, max_snapshots_per_page=10)
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        await create_user(client, email="editor@example.com")
        await sign_in(client, email="editor@example.com")

        create_html = (await client.get("/builder/new")).text
        created = await client.post(
            "/builder/new",
            data={
                "_token": _csrf(create_html),
                "title": "About Us",
                "slug": "about",
                "preset": "blank",
            },
        )
        created.assert_status(303)
        edit_url = created.headers["location"]
        page_id = int(edit_url.rstrip("/").split("/")[-2])

        editor_html = (await client.get(edit_url)).text
        csrf = _csrf(editor_html)

        # Save change #1 -> records before_update snapshot of original blank page
        save1 = await client.put(
            f"/builder/{page_id}",
            json={
                "title": "About Us v2",
                "blocks": [{"id": "h1", "type": "heading", "props": {"text": "Our Story"}}],
            },
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        save1.assert_ok()

        # Saving identical content does NOT create a duplicate snapshot
        save_noop = await client.put(
            f"/builder/{page_id}",
            json={
                "title": "About Us v2",
                "blocks": [{"id": "h1", "type": "heading", "props": {"text": "Our Story"}}],
            },
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        save_noop.assert_ok()

        # Publish -> records before_publish snapshot
        pub = await client.post(
            f"/builder/{page_id}/publish",
            json={},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        pub.assert_ok()

        # Unpublish -> records before_unpublish snapshot
        unpub = await client.post(
            f"/builder/{page_id}/unpublish",
            json={},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        unpub.assert_ok()

        # Studio History JSON API lists all 3 automatic snapshots
        hist = await client.get(
            f"/builder/snapshots?page_id={page_id}",
            headers={"Accept": "application/json"},
        )
        hist.assert_ok()
        reasons = [s["reason"] for s in hist.json()["snapshots"]]
        assert reasons == ["before_unpublish", "before_publish", "before_update"]

        # Create manual snapshot from Studio API
        manual = await client.post(
            f"/builder/{page_id}/snapshots",
            json={"note": "Before big redesign"},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        manual.assert_status(201)
        assert manual.json()["snapshot"]["note"] == "Before big redesign"

        # Restore earliest snapshot via Studio JSON API -> returns live rendered HTML
        first_snap_id = hist.json()["snapshots"][-1]["id"]
        restored = await client.post(
            f"/builder/snapshots/{first_snap_id}/restore",
            json={},
            headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
        )
        restored.assert_ok()
        assert restored.json()["title"] == "About Us"
        assert restored.json()["safety_snapshot_id"] is not None

        # Delete the page -> records before_delete snapshot so it can be recovered!
        deleted = await client.post(
            f"/builder/{page_id}/delete",
            data={"_token": csrf},
        )
        deleted.assert_status(303)
        (await client.get(edit_url)).assert_not_found()

        async with client.app.scope():
            del_snaps = await list_snapshots(slug="about")
            del_snap = next(s for s in del_snaps if s.reason == "before_delete")
            recovered_page, safety = await restore_snapshot(del_snap.id)
            assert safety is None
            assert recovered_page.slug == "about"
            assert recovered_page.title == "About Us"


async def test_snapshot_retention_cap_and_startup_validation() -> None:
    """max_snapshots_per_page prunes old revisions and rejects negative values on startup."""
    with pytest.raises(StartupError):
        App(app_options(PagesPackage(max_snapshots_per_page=-1)))

    pkg = PagesPackage(can_edit=anyone, max_snapshots_per_page=2)
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        await create_user(client, email="cap@example.com")
        await sign_in(client, email="cap@example.com")

        async with client.app.scope():
            page = await _seed_page("capped", "V0")
            page_id = page.id

        csrf = _csrf((await client.get(f"/builder/{page_id}/edit")).text)
        for idx in range(1, 5):
            resp = await client.put(
                f"/builder/{page_id}",
                json={"title": f"V{idx}", "blocks": []},
                headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
            )
            resp.assert_ok()

        async with client.app.scope():
            snaps = await list_snapshots(page_id=page_id)
            assert len(snaps) == 2
            assert [s.title for s in snaps] == ["V3", "V2"]


async def test_web_ui_export_import_dry_run_and_snapshots_pages() -> None:
    """Web UI routes support downloading JSON, dry-run preview, import apply, and batch rollback."""
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        await create_user(client, email="web@example.com")
        await sign_in(client, email="web@example.com")

        async with client.app.scope():
            page = await _seed_page("landing", "Original Landing", status="published")
            page_id = page.id

        # Single-page & full export downloads
        single_exp = await client.get(f"/builder/{page_id}/export")
        single_exp.assert_ok()
        assert "page-landing.json" in single_exp.headers["content-disposition"]
        exported = json.loads(single_exp.text)
        assert exported["pages"][0]["slug"] == "landing"

        all_exp = await client.get("/builder/export")
        all_exp.assert_ok()
        assert "karu-pages-export.json" in all_exp.headers["content-disposition"]

        # Modify exported bundle to simulate incoming dev changes
        exported["pages"][0]["title"] = "Updated From Staging"
        exported["pages"].append(
            {"slug": "new-campaign", "title": "New Campaign", "status": "draft", "blocks": []}
        )

        # Dry-run preview via Web UI
        import_page = await client.get("/builder/import")
        import_page.assert_ok().assert_see("Import and export pages")
        csrf = _csrf(import_page.text)

        preview_resp = await client.post(
            "/builder/import",
            data={
                "_token": csrf,
                "intent": "preview",
                "mode": "upsert",
                "status_policy": "preserve",
                "note": "Staging push",
                "bundle_json": json.dumps(exported),
            },
        )
        preview_resp.assert_ok().assert_see("Preview of the import").assert_see("new-campaign")

        # A field left empty stays empty; it is not the text "None".
        empty = await client.post(
            "/builder/import",
            data={"_token": csrf, "intent": "preview", "note": "", "bundle_json": ""},
        )
        empty.assert_status(422).assert_see("Choose an exported file first.")
        assert 'value="None"' not in empty.text
        # An empty intent only previews.
        unsure = await client.post(
            "/builder/import",
            data={"_token": csrf, "intent": "", "bundle_json": json.dumps(exported)},
        )
        unsure.assert_ok().assert_see("Preview of the import")

        # Apply import via Web UI -> redirects to Snapshots filtered by backup batch
        apply_resp = await client.post(
            "/builder/import",
            data={
                "_token": csrf,
                "intent": "apply",
                "mode": "upsert",
                "status_policy": "preserve",
                "note": "Staging push",
                "bundle_json": json.dumps(exported),
            },
        )
        apply_resp.assert_status(303)
        snaps_location = apply_resp.headers["location"]
        assert "/builder/snapshots?batch=imp_" in snaps_location
        batch_id = snaps_location.split("batch=")[-1]

        snaps_page = await client.get(snaps_location)
        snaps_page.assert_ok().assert_see(batch_id).assert_see("Restore all")

        # Roll back the entire batch via Web UI
        rb_resp = await client.post(
            f"/builder/snapshots/batches/{batch_id}/restore",
            data={"_token": _csrf(snaps_page.text)},
        )
        rb_resp.assert_status(303)

        async with client.app.scope():
            async with db.session(read_only=True) as session:
                landing = (
                    await session.scalars(sa.select(Page).where(Page.slug == "landing"))
                ).first()
            assert landing is not None and landing.title == "Original Landing"


async def test_cli_export_import_snapshot_and_rollback_commands(tmp_path: Path) -> None:
    """CLI commands support full terminal dev->prod sync and rollback workflows."""
    bundle_file = tmp_path / "sync-bundle.json"

    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as dev,
        dev.refresh_database(),
        Browser(app_options(PagesPackage(can_edit=anyone))) as prod,
        prod.refresh_database(),
    ):
        # Dev: create and publish a page, then export to file
        (
            await dev.command().run("pages:create", "launch", "--title", "Launch v2", "--publish")
        ).assert_success()
        (
            await dev.command().run("pages:export", str(bundle_file), "--published-only")
        ).assert_success()
        assert bundle_file.is_file()

        # Prod: create an older version of 'launch'
        (
            await prod.command().run("pages:create", "launch", "--title", "Launch v1", "--publish")
        ).assert_success()

        # Prod: dry-run import
        dry = await prod.command().run("pages:import", str(bundle_file), "--dry-run")
        dry.assert_success()
        assert "[DRY RUN]" in dry.output

        # Prod: real import as draft for review (creates auto-backup batch)
        imp = await prod.command().run(
            "pages:import", str(bundle_file), "--as-draft", "--note", "CLI sync"
        )
        imp.assert_success()
        assert "pages:rollback imp_" in imp.output

        # List snapshots via CLI
        listed = await prod.command().run("pages:snapshots", "--slug", "launch")
        listed.assert_success()
        assert "before_import" in listed.output

        # Manual full-site snapshot via CLI
        (
            await prod.command().run("pages:snapshot", "--all", "--note", "Pre-rollback")
        ).assert_success()

        # Find the import batch ID and roll it back via CLI
        async with prod.app.scope(), db.session(read_only=True) as session:
            snap = (
                await session.scalars(
                    sa.select(PageSnapshot).where(PageSnapshot.reason == "before_import")
                )
            ).first()
            assert snap is not None and snap.batch_id is not None
            batch_id = snap.batch_id

        (await prod.command().run("pages:rollback", batch_id)).assert_success()

        async with prod.app.scope(), db.session(read_only=True) as session:
            page = (await session.scalars(sa.select(Page).where(Page.slug == "launch"))).first()
            assert page is not None
            assert page.title == "Launch v1"
            assert page.status == "published"


@pytest.mark.parametrize("deleted", [False, True])
async def test_restoring_a_snapshot_does_not_publish_unpublished_edits(deleted: bool) -> None:
    async with Browser(app_options()) as client, client.refresh_database(), client.app.scope():
        async with db.session() as session:
            draft, live = (
                [{"id": text, "type": "heading", "props": {"text": text, "level": "h1"}}]
                for text in ("draft", "live")
            )
            page = Page(title="Draft title", slug="about", status="published", blocks=draft)
            page.published_title = "Live title"
            page.published_description = "Live description"
            page.published_og_image = ""
            page.published_blocks = live
            session.add(page)
        snapshot = await create_snapshot(page.id)
        async with db.session() as session:
            current = await session.get_one(Page, page.id)
            if deleted:
                await session.delete(current)
            else:
                current.title = current.published_title = "Later title"

        restored, _ = await restore_snapshot(snapshot.id)

        assert restored.title == "Draft title"
        assert restored.live_title == "Live title"
        assert restored.live_description == "Live description"
        assert restored.blocks[0]["props"]["text"] == "draft"
        assert restored.live_blocks[0]["props"]["text"] == "live"
        assert restored.has_unpublished_changes


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("batch", [False, True])
async def test_restoring_a_draft_copy_never_takes_a_live_page_offline(
    legacy: bool, batch: bool
) -> None:
    async with Browser(app_options()) as client, client.refresh_database(), client.app.scope():
        old, new = (
            [{"id": text, "type": "heading", "props": {"text": text, "level": "h1"}}]
            for text in ("old", "new")
        )
        async with db.session() as session:
            page = Page(title="Old", slug="start", status="draft", blocks=old)
            session.add(page)
        snapshot = await create_snapshot(page.id, batch_id="b1")
        async with db.session() as session:
            current = await session.get_one(Page, page.id)
            current.status, current.title, current.blocks = "published", "New", new
            current.slug = "home"
            current.publish_at = dates.now() + timedelta(days=1)
            if legacy:  # published, with the one copy an earlier version kept
                kept = await session.get_one(PageSnapshot, snapshot.id)
                kept.status = "published"

        if batch:
            report = await restore_batch("b1")
            assert report.unpublished == ("home",)
        else:
            await restore_snapshot(snapshot.id)

        async with db.session(read_only=True) as session:
            restored = await session.get_one(Page, page.id)
        assert (restored.status, restored.slug) == ("published", "home")
        assert (restored.title, restored.live_title) == ("Old", "New")
        assert restored.blocks[0]["props"]["text"] == "old"
        assert restored.live_blocks[0]["props"]["text"] == "new"
        assert restored.has_unpublished_changes
        assert restored.publish_at is None


@pytest.mark.parametrize("batch", [False, True])
async def test_a_restore_that_moves_a_live_page_redirects_its_address(batch: bool) -> None:
    async with Browser(app_options()) as client, client.refresh_database(), client.app.scope():
        async with db.session() as session:
            page = Page(title="About", slug="old", status="published", blocks=[])
            session.add(page)
        snapshot = await create_snapshot(page.id, batch_id="b1")
        async with db.session() as session:
            (await session.get_one(Page, page.id)).slug = "new"

        await (restore_batch("b1") if batch else restore_snapshot(snapshot.id))

        async with db.session(read_only=True) as session:
            redirect = (await session.scalars(sa.select(PageRedirect))).one()
        assert (redirect.from_slug, redirect.to_slug) == ("new", "old")


async def test_a_copy_from_before_an_upgrade_recreates_a_deleted_page_as_a_draft() -> None:
    async with Browser(app_options()) as client, client.refresh_database(), client.app.scope():
        async with db.session() as session:
            page = Page(title="About", slug="about", status="published", blocks=[])
            session.add(page)
        snapshot = await create_snapshot(page.id)
        async with db.session() as session:
            (await session.get_one(PageSnapshot, snapshot.id)).published_title = None
            await session.delete(await session.get_one(Page, page.id))

        restored, _ = await restore_snapshot(snapshot.id)

        assert restored.status == "draft"
