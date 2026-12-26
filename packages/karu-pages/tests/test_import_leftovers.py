"""Small cases of export, import, the homepage redirect and snapshot previews."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from karu import db
from karu.testing import CommandTester
from pages_app import Browser, app_options, create_user, sign_in
from test_bundle_site import _image, _png

from karu_pages import (
    BundleError,
    MediaAsset,
    Page,
    PageMenu,
    PagesPackage,
    SiteChrome,
    SyncedBlock,
    SyncedBlockSaved,
    anyone,
    create_snapshot,
    dumps_bundle,
    export_bundle,
    import_bundle,
    restore_batch,
)
from karu_pages.bundle_media import add_media
from karu_pages.media import media_url, save_media_bytes


@asynccontextmanager
async def _site(**options: Any) -> AsyncGenerator[Browser]:
    package = PagesPackage(can_edit=anyone, **options)
    async with (
        Browser(app_options(package)) as client,
        client.refresh_database(),
        client.app.scope(),
    ):
        yield client


async def _add(*rows: Any) -> None:
    async with db.session() as session:
        session.add_all(rows)


def _text(text: str) -> dict[str, Any]:
    return {"id": "t1", "type": "text", "props": {"body": text}}


def _bundle(**parts: Any) -> dict[str, Any]:
    return {"format": "karu-pages", "version": 2, "pages": [], **parts}


async def test_an_import_publishes_a_draft_that_already_matches_the_bundle() -> None:
    page = {"slug": "home", "title": "Home", "status": "published", "blocks": [_text("new")]}
    async with _site():
        await import_bundle(_bundle(pages=[page]))
        # An edit that is saved but not published: the draft is new, visitors see the old copy.
        async with db.session() as session:
            row = (await session.scalars(sa.select(Page))).one()
            row.published_blocks = [_text("old")]
        assert (await import_bundle(_bundle(pages=[page]), dry_run=True)).updated == ("home",)
        assert (await import_bundle(_bundle(pages=[page]))).updated == ("home",)
        async with db.session(read_only=True) as session:
            row = (await session.scalars(sa.select(Page))).one()
        assert row.live_blocks[0]["props"]["body"] == "new"


async def test_a_rollback_brings_back_the_copy_that_visitors_saw() -> None:
    page = {"slug": "home", "title": "Home", "status": "published", "blocks": [_text("new")]}
    async with _site():
        await import_bundle(_bundle(pages=[page]))
        async with db.session() as session:
            row = (await session.scalars(sa.select(Page))).one()
            row.published_title, row.published_blocks = "Before", [_text("old")]
        report = await import_bundle(_bundle(pages=[page]))
        assert report.batch_id is not None
        await restore_batch(report.batch_id)
        async with db.session(read_only=True) as session:
            row = (await session.scalars(sa.select(Page))).one()
        assert (row.live_title, row.live_blocks[0]["props"]["body"]) == ("Before", "old")


async def _image_bundle() -> str:
    async with _site():
        asset = await save_media_bytes(filename="a.png", data=_png(1))
        await _add(Page(title="Shot", slug="shot", blocks=[_image(media_url(asset.id))]))
        return dumps_bundle(await export_bundle())


async def _stored_addresses() -> list[str]:
    async with db.session(read_only=True) as session:
        return [media_url(i) for i in (await session.scalars(sa.select(MediaAsset.id))).all()]


@pytest.mark.parametrize("fails", [False, True])
async def test_an_import_keeps_images_that_a_concurrent_one_uses(
    monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    raw = await _image_bundle()

    async def overtaken(*args: Any, **kwargs: Any) -> dict[str, str]:
        addresses = await add_media(*args, **kwargs)
        monkeypatch.setattr("karu_pages.sync.add_media", add_media)
        # A second import of the bundle reuses the image and writes first.
        assert (await import_bundle(raw)).media_reused == 1
        if fails:
            monkeypatch.setattr("karu_pages.sync.apply_bundle_chrome", _fail)
        return addresses

    async with _site():
        monkeypatch.setattr("karu_pages.sync.add_media", overtaken)
        if fails:
            with pytest.raises(RuntimeError):
                await import_bundle(raw)
        else:
            await import_bundle(raw)
        async with db.session(read_only=True) as session:
            page = (await session.scalars(sa.select(Page))).one()
        (address,) = await _stored_addresses()
        assert address in json.dumps(page.blocks)


async def _fail(*args: Any, **kwargs: Any) -> bool:
    raise RuntimeError("the write failed")


async def test_an_import_asks_for_a_retry_when_a_skipped_entry_must_be_written_after_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = await _image_bundle()

    async def overtaken(*args: Any, **kwargs: Any) -> dict[str, str]:
        async with db.session() as session:
            await session.execute(sa.delete(Page))
        return await add_media(*args, **kwargs)

    async with _site():
        await _add(Page(title="Mine", slug="shot"))
        monkeypatch.setattr("karu_pages.sync.add_media", overtaken)
        with pytest.raises(BundleError, match="retry"):
            await import_bundle(raw, mode="create_only")
        async with db.session(read_only=True) as session:
            assert (await session.scalars(sa.select(Page))).all() == []


async def test_imported_synced_sections_fire_their_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[object] = []

    async def note(event: object) -> None:
        events.append(event)

    async with _site():
        await _add(SyncedBlock(name="Offer", slug="offer", blocks=[_text("old")]))
        monkeypatch.setattr("karu_pages.sync.emit", note)
        sections = [
            {"slug": "offer", "name": "Offer", "blocks": [_text("new")]},
            {"slug": "news", "name": "News", "blocks": []},
        ]
        report = await import_bundle(_bundle(synced_blocks=sections))
        async with db.session(read_only=True) as session:
            ids = {s.slug: s.id for s in (await session.scalars(sa.select(SyncedBlock))).all()}
    saved = {
        (e.slug, e.action, e.synced_block_id) for e in events if isinstance(e, SyncedBlockSaved)
    }
    (backup,) = report.synced_backups
    assert saved == {
        ("offer", "updated", ids["offer"]),
        ("news", "created", ids["news"]),
        (backup, "created", ids[backup]),
    }


@pytest.mark.parametrize("dry_run", [True, False])
async def test_an_import_stores_only_the_images_of_what_it_writes(dry_run: bool) -> None:
    async with _site():
        images = [
            await save_media_bytes(filename=f"{shade}.png", data=_png(shade)) for shade in range(3)
        ]
        urls = [media_url(asset.id) for asset in images]
        await _add(
            Page(title="Kept", slug="kept", blocks=[_image(urls[0])]),
            Page(title="Added", slug="added", blocks=[_image(urls[1])]),
            SiteChrome(
                kind="header", name="Main", slug="main", locale="en", blocks=[_image(urls[2])]
            ),
        )
        raw = dumps_bundle(await export_bundle())
    async with _site():
        await _add(Page(title="Mine", slug="kept"))
        report = await import_bundle(raw, mode="create_only", dry_run=dry_run)
        assert report.skipped == ("kept",)
        assert report.media_added == 2
        async with db.session(read_only=True) as session:
            stored = sorted((await session.scalars(sa.select(MediaAsset.filename))).all())
        assert stored == ([] if dry_run else ["1.png", "2.png"])


async def test_an_import_as_drafts_says_why_it_creates_no_header() -> None:
    sections = [{"slug": "site-header", "name": "Header", "blocks": []}]
    async with _site() as client:
        report = await import_bundle(_bundle(synced_blocks=sections), status_policy="draft")
        assert report.synced_held == ("site-header",)
        await create_user(client)
        await sign_in(client)
        page = await client.get("/builder/import")
        token = page.text.split('name="_token" value="', 1)[1].split('"', 1)[0]
        preview = await client.post(
            "/builder/import",
            data={
                "_token": token,
                "status_policy": "draft",
                "intent": "preview",
                "bundle_json": dumps_bundle(_bundle(synced_blocks=sections)),
            },
        )
        preview.assert_ok().assert_see("would show on live pages at once")
        preview.assert_dont_see("Synced sections left as they are")


async def test_the_export_command_says_what_is_too_large_to_import(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _site() as client:
        await _add(Page(title="One", slug="one"), Page(title="Two", slug="two"))
        monkeypatch.setattr("karu_pages.bundle.MAX_IMPORT_PAGES", 1)
        monkeypatch.setattr("karu_pages.bundle.MAX_IMPORT_BYTES", 10)
        target = str(tmp_path / "out.json")
        result = await CommandTester(client.app).run("pages:export", target)
        piped = await CommandTester(client.app).run("pages:export")
    assert json.loads(piped.output)["pages"]
    result.assert_success()
    assert "2 pages, but an import takes at most 1" in result.output
    assert "MB cap" in result.output


async def test_the_redirect_to_the_default_homepage_keeps_the_rest_of_the_query() -> None:
    async with _site(mount_homepage=True) as client:
        await _add(Page(title="Home", slug="home", status="published", is_homepage=True))
        moved = await client.get("/?utm_source=mail&locale=es&tag=a&tag=b")
        moved.assert_redirect("/?locale=en&utm_source=mail&tag=a&tag=b")


@pytest.mark.parametrize("homepage", [False, True])
async def test_a_snapshot_preview_marks_the_current_page_in_the_menu(homepage: bool) -> None:
    href = "/" if homepage else "/pages/about"
    header = {"id": "m1", "type": "navbar", "props": {"menu_slug": "main"}}
    async with _site(mount_homepage=True) as client:
        await _add(
            PageMenu(
                name="Main",
                slug="main",
                items=[{"id": "a", "label": "About", "type": "url", "url": href}],
            ),
            SiteChrome(
                kind="header", name="H", slug="h", locale="en", is_default=True, blocks=[header]
            ),
            Page(title="About", slug="about", status="published", is_homepage=homepage),
        )
        async with db.session(read_only=True) as session:
            page = (await session.scalars(sa.select(Page))).one()
        snapshot = await create_snapshot(page.id)
        await create_user(client)
        await sign_in(client)
        shown = await client.get(f"/builder/snapshots/{snapshot.id}/preview")
    shown.assert_ok().assert_see(f'href="{href}" aria-current="page"')
