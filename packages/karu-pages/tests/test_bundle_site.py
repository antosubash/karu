"""A bundle carries a whole site: pages, homepage, images and synced sections."""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import zlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import sqlalchemy as sa
from karu import db
from pages_app import Browser, app_options

from karu_pages import (
    BundleError,
    MediaAsset,
    MenuSaved,
    Page,
    PageMenu,
    PagesPackage,
    SyncedBlock,
    anyone,
    dumps_bundle,
    export_bundle,
    import_bundle,
    parse_bundle,
)
from karu_pages.bundle_sections import sync_sections
from karu_pages.components import ComponentRegistry
from karu_pages.media import media_disk, media_url, save_media_bytes


def _png(shade: int = 0) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(bytes([0, shade, shade, shade]))
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    )


@asynccontextmanager
async def _site() -> AsyncGenerator[None]:
    async with (
        Browser(app_options(PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
        client.app.scope(),
    ):
        yield


async def _add(row: Any) -> None:
    async with db.session() as session:
        session.add(row)


async def _page(slug: str) -> Page:
    async with db.session(read_only=True) as session:
        return (await session.scalars(sa.select(Page).where(Page.slug == slug))).one()


async def _sections() -> dict[str, SyncedBlock]:
    async with db.session(read_only=True) as session:
        return {item.slug: item for item in (await session.scalars(sa.select(SyncedBlock))).all()}


async def _media() -> list[MediaAsset]:
    async with db.session(read_only=True) as session:
        return list((await session.scalars(sa.select(MediaAsset).order_by(MediaAsset.id))).all())


def _image(url: str) -> dict[str, Any]:
    return {"id": "img1", "type": "image", "props": {"src": url, "alt": "Logo"}}


def _text(text: str) -> dict[str, Any]:
    return {"id": "t1", "type": "heading", "props": {"text": text, "level": "h2"}}


def _use(slug: str) -> dict[str, Any]:
    return {"id": "s1", "type": "synced-block", "props": {"synced_slug": slug}}


def _section(slug: str, *blocks: dict[str, Any]) -> SyncedBlock:
    return SyncedBlock(name=slug.title(), slug=slug, blocks=list(blocks))


def _home(blocks: list[dict[str, Any]], og_image: str = "") -> Page:
    return Page(
        title="Home",
        slug="home",
        locale="en",
        status="published",
        is_homepage=True,
        canonical_url="https://example.com/",
        og_image=og_image,
        blocks=blocks,
    )


async def _exported_site() -> str:
    async with _site():
        hero = await save_media_bytes(filename="hero.png", data=_png(1))
        logo = await save_media_bytes(filename="logo.png", data=_png(2), alt="Our logo")
        await _add(_home([_image(media_url(hero.id)), _use("promo")], media_url(hero.id)))
        await _add(_section("promo", _image(media_url(logo.id)), _use("nested")))
        await _add(_section("nested", _text("Inside")))
        await _add(_section("unused", _text("Elsewhere")))
        return dumps_bundle(await export_bundle())


async def test_a_site_arrives_complete_in_an_app_that_numbers_images_differently() -> None:
    raw = await _exported_site()
    async with _site():
        first = await save_media_bytes(filename="other.png", data=_png(9))
        preview = await import_bundle(raw, dry_run=True)
        assert (preview.media_added, len(preview.synced_created)) == (2, 3)
        assert len(await _media()) == 1

        report = await import_bundle(raw)
        assert report.created == ("home",)
        assert report.media_added == 2

        home = await _page("home")
        assert home.is_homepage
        assert home.canonical_url == "https://example.com/"
        images = {asset.filename: asset for asset in await _media()}
        assert images["logo.png"].alt == "Our logo"
        assert first.id != images["hero.png"].id
        hero_url = media_url(images["hero.png"].id)
        assert home.og_image == hero_url
        assert home.blocks[0]["props"]["src"] == hero_url
        assert home.published_blocks is not None
        assert home.published_blocks[0]["props"]["src"] == hero_url
        sections = await _sections()
        assert sorted(sections) == ["nested", "promo", "unused"]
        logo_url = media_url(images["logo.png"].id)
        assert sections["promo"].blocks[0]["props"]["src"] == logo_url
        assert await media_disk().get(images["logo.png"].storage_path) == _png(2)

        again = await import_bundle(raw)
        assert again.unchanged == ("home",)
        assert (again.media_added, again.media_reused) == (0, 2)
        assert not again.synced_updated
        assert len(await _media()) == 3


async def test_an_export_of_some_pages_carries_only_what_they_show() -> None:
    async with _site():
        await _add(_home([_use("promo")]))
        await _add(_section("promo", _use("nested")))
        await _add(_section("nested", _text("Inside")))
        await _add(_section("unused", _text("Elsewhere")))
        bundle = await export_bundle(slugs=["home"])
        assert [item["slug"] for item in bundle["synced_blocks"]] == ["nested", "promo"]


async def test_an_image_whose_file_is_gone_is_reported() -> None:
    async with _site():
        asset = await save_media_bytes(filename="a.png", data=_png())
        url = media_url(asset.id)
        await _add(_home([_image(url)]))
        await media_disk().delete(asset.storage_path)
        bundle = await export_bundle()
        assert bundle["media"] == []
        assert bundle["missing_media"] == [url]


async def test_a_changed_section_is_copied_before_it_is_replaced() -> None:
    raw = await _exported_site()
    async with _site():
        await _add(_section("nested", _text("Mine")))
        report = await import_bundle(raw)
        assert report.synced_updated == ("nested",)
        sections = await _sections()
        assert sections["nested"].blocks[0]["props"]["text"] == "Inside"
        (copy_slug,) = report.synced_backups
        assert sections[copy_slug].blocks[0]["props"]["text"] == "Mine"


@pytest.mark.parametrize(
    ("options"),
    [{"status_policy": "draft"}, {"mode": "create_only"}],
)
async def test_careful_imports_leave_live_sections_and_the_homepage(
    options: dict[str, str],
) -> None:
    raw = await _exported_site()
    async with _site():
        await _add(_section("nested", _text("Mine")))
        await _add(Page(title="Old", slug="old", locale="en", status="published", is_homepage=True))
        report = await import_bundle(
            raw,
            mode=options.get("mode", "upsert"),
            status_policy=options.get("status_policy", "preserve"),
        )
        assert report.synced_skipped == ("nested",)
        assert (await _sections())["nested"].blocks[0]["props"]["text"] == "Mine"
        assert not report.homepages
        assert (await _page("old")).is_homepage
        assert not (await _page("home")).is_homepage
        if "status_policy" in options:
            assert (await import_bundle(raw, status_policy="draft")).unchanged == ("home",)


async def test_update_only_creates_no_section() -> None:
    raw = await _exported_site()
    async with _site():
        report = await import_bundle(raw, mode="update_only")
        assert not report.synced_created
        assert await _sections() == {}


async def test_a_version_1_bundle_keeps_the_homepage_and_canonical_url() -> None:
    old = {
        "format": "karu-pages",
        "version": 1,
        "pages": [{"slug": "home", "title": "New title", "status": "published", "blocks": []}],
    }
    async with _site():
        await _add(_home([]))
        assert (await import_bundle(old)).updated == ("home",)
        page = await _page("home")
        assert page.is_homepage
        assert page.canonical_url == "https://example.com/"


async def test_images_are_removed_again_when_the_write_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = await _exported_site()

    async def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("disk full")

    async with _site():
        monkeypatch.setattr("karu_pages.sync.sync_sections", fail)
        with pytest.raises(RuntimeError, match="disk full"):
            await import_bundle(raw)
        assert await _media() == []


@pytest.mark.parametrize(
    "entry",
    [
        {"urls": ["/pages/_media/1"], "data": base64.b64encode(b"<svg></svg>" * 3).decode()},
        {"urls": ["/pages/_media/1"], "data": "not base64!"},
        {"urls": ["https://elsewhere.example/x.png"], "data": base64.b64encode(_png()).decode()},
        {"urls": "/pages/_media/1", "data": base64.b64encode(_png()).decode()},
    ],
)
async def test_a_media_entry_that_is_not_an_image_of_a_page_is_refused(
    entry: dict[str, Any],
) -> None:
    bundle = {"format": "karu-pages", "version": 2, "pages": [], "media": [entry]}
    async with _site():
        with pytest.raises(BundleError):
            await import_bundle(json.dumps(bundle))
        assert await _media() == []


async def test_a_live_page_takes_over_the_homepage_and_the_preview_says_so() -> None:
    raw = await _exported_site()
    async with _site():
        await _add(Page(title="Old", slug="old", locale="en", status="published", is_homepage=True))
        assert (await import_bundle(raw, dry_run=True)).homepages == ("home",)
        assert (await import_bundle(raw)).homepages == ("home",)
        assert (await _page("home")).is_homepage
        assert not (await _page("old")).is_homepage


async def test_an_import_never_just_removes_a_homepage_or_replaces_a_canonical_url() -> None:
    bundle = {
        "format": "karu-pages",
        "version": 2,
        "pages": [
            {
                "slug": "home",
                "title": "New title",
                "status": "published",
                "is_homepage": False,
                "canonical_url": "https://staging.example.com/",
                "blocks": [],
            },
            {"slug": "new", "title": "New", "status": "draft", "is_homepage": True, "blocks": []},
        ],
    }
    async with _site():
        await _add(_home([]))
        await import_bundle(bundle)
        page = await _page("home")
        assert page.is_homepage
        assert page.canonical_url == "https://example.com/"
        assert not (await _page("new")).is_homepage


async def test_a_listener_that_fails_after_the_import_keeps_its_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = await _exported_site()

    async def fail(event: object) -> None:
        raise RuntimeError("cdn down")

    async with _site():
        monkeypatch.setattr("karu_pages.sync.emit", fail)
        with pytest.raises(RuntimeError, match="cdn down"):
            await import_bundle(raw)
        assert len(await _media()) == 2
        for asset in await _media():
            assert await media_disk().get(asset.storage_path)


async def test_the_preview_sees_a_change_between_images_with_the_same_address() -> None:
    async def site(shade: int) -> str:
        asset = await save_media_bytes(filename="a.png", data=_png(shade))
        await _add(_home([_image(media_url(asset.id))]))
        return dumps_bundle(await export_bundle())

    async with _site():
        raw = await site(1)
    async with _site():
        await site(2)
        assert (await import_bundle(raw, dry_run=True)).updated == ("home",)
        assert (await import_bundle(raw)).updated == ("home",)


async def test_an_image_named_by_its_builder_address_is_exported() -> None:
    async with _site():
        asset = await save_media_bytes(filename="a.png", data=_png())
        await _add(_home([_image(f"/builder/media/{asset.id}/file")]))
        bundle = await export_bundle()
        assert bundle["media"][0]["urls"] == [f"/builder/media/{asset.id}/file"]


async def test_sections_with_long_names_are_each_copied() -> None:
    slugs = ["x" * 150 + end for end in ("a", "b")]
    bundle = {
        "format": "karu-pages",
        "version": 2,
        "pages": [],
        "synced_blocks": [{"slug": slug, "name": "New", "blocks": []} for slug in slugs],
    }
    async with _site():
        for slug in slugs:
            await _add(SyncedBlock(name="Old", slug=slug, blocks=[]))
        report = await import_bundle(bundle)
        assert len(set(report.synced_backups)) == 2


async def test_published_only_exports_what_visitors_see() -> None:
    async with _site():
        page = _home([_text("Draft edit")])
        page.published_title = "Home"
        page.published_description = ""
        page.published_og_image = ""
        page.published_blocks = [_text("Live")]
        await _add(page)
        bundle = await export_bundle(published_only=True)
        assert bundle["pages"][0]["blocks"][0]["props"]["text"] == "Live"


@pytest.mark.parametrize("cancelled", [False, True])
async def test_a_failure_after_the_commit_keeps_the_images(
    monkeypatch: pytest.MonkeyPatch, cancelled: bool
) -> None:
    raw = await _exported_site()
    error: type[BaseException] = asyncio.CancelledError if cancelled else RuntimeError

    writing: list[bool] = []
    real_session = db.session

    async def mark(*args: Any, **kwargs: Any) -> Any:
        if "saved" in kwargs:  # The write, not the plan before it.
            writing.append(True)
        return await sync_sections(*args, **kwargs)

    @asynccontextmanager
    async def fail_after_commit(*, read_only: bool = False) -> AsyncGenerator[Any]:
        async with real_session(read_only=read_only) as session:
            yield session
        if writing:
            writing.clear()
            raise error

    async with _site():
        monkeypatch.setattr("karu_pages.sync.sync_sections", mark)
        monkeypatch.setattr(db, "session", fail_after_commit)
        with pytest.raises(error):
            await import_bundle(raw)
        assert await _page("home")
        assert len(await _media()) == 2


async def test_a_bundle_naming_two_homepages_for_a_language_is_refused() -> None:
    def entry(slug: str, locale: str = "en") -> dict[str, Any]:
        return {"slug": slug, "locale": locale, "title": "New", "is_homepage": True, "blocks": []}

    bundle = {"format": "karu-pages", "version": 2, "pages": [entry("a"), entry("b")]}
    async with _site():
        with pytest.raises(BundleError) as refused:
            await import_bundle(bundle)
        assert "second homepage" in refused.value.errors[0]
        bundle["pages"] = [entry("a"), entry("b", "es")]
        assert (await import_bundle(bundle)).created == ("a", "b")


def test_a_bundle_without_images_can_be_checked_outside_an_app() -> None:
    raw = {"format": "karu-pages", "version": 1, "pages": []}
    assert parse_bundle(raw, ComponentRegistry([])) == []


async def test_an_image_that_a_menu_links_to_travels_and_listeners_hear_of_the_menu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _site():
        asset = await save_media_bytes(filename="map.png", data=_png(7))
        item = {"label": "Map", "kind": "url", "url": media_url(asset.id), "children": []}
        await _add(PageMenu(name="Main", slug="main", locale="en", items=[item]))
        raw = dumps_bundle(await export_bundle())
    assert len(json.loads(raw)["media"]) == 1

    async with _site():
        await save_media_bytes(filename="other.png", data=_png(9))  # takes the same number
        heard: list[Any] = []

        async def hear(event: Any) -> None:
            heard.append(event)

        monkeypatch.setattr("karu_pages.sync.emit", hear)
        report = await import_bundle(raw)
        async with db.session(read_only=True) as session:
            menu = (await session.scalars(sa.select(PageMenu))).one()
        (added,) = [a for a in await _media() if a.filename == "map.png"]
        address = media_url(added.id)

    assert report.media_added == 1
    assert menu.items[0]["url"] == address
    assert [(e.slug, e.action, e.menu_id) for e in heard if isinstance(e, MenuSaved)] == [
        ("main", "created", menu.id)
    ]
