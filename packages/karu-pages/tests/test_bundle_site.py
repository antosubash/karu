"""A bundle carries a whole site: pages, homepage, images and synced sections."""

from __future__ import annotations

import base64
import json
import struct
import zlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import sqlalchemy as sa
from karu import db
from pages_app import Browser, app_options

from karu_pages import (
    BundleError,
    MediaAsset,
    Page,
    PagesPackage,
    SyncedBlock,
    anyone,
    dumps_bundle,
    export_bundle,
    import_bundle,
)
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
async def _site() -> AsyncIterator[None]:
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
        report = await import_bundle(raw, **options)
        assert report.synced_skipped == ("nested",)
        assert (await _sections())["nested"].blocks[0]["props"]["text"] == "Mine"
        if "status_policy" in options:
            assert (await _page("old")).is_homepage
            assert not (await _page("home")).is_homepage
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
