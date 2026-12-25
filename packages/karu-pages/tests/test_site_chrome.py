"""The site header, menu and footer around published pages."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import sqlalchemy as sa
from karu import db
from pages_app import Browser, app_options, create_user, extract_meta_csrf, sign_in

from karu_pages import Page, PagesPackage, SyncedBlock, anyone, export_bundle, import_bundle


@asynccontextmanager
async def _site(package: PagesPackage | None = None) -> AsyncGenerator[Browser]:
    async with (
        Browser(app_options(package or PagesPackage(can_edit=anyone))) as client,
        client.refresh_database(),
    ):
        yield client


async def _add(client: Browser, *rows: Any) -> None:
    async with client.app.scope(), db.session() as session:
        session.add_all(rows)


def _page(slug: str = "about", locale: str = "en") -> Page:
    return Page(
        title="About",
        slug=slug,
        locale=locale,
        status="published",
        published_title="About",
        published_blocks=[],
        blocks=[],
    )


def _heading(text: str) -> dict[str, Any]:
    return {"id": f"h-{text}", "type": "heading", "props": {"text": text, "level": "h2"}}


def _section(slug: str, *blocks: dict[str, Any]) -> SyncedBlock:
    return SyncedBlock(name=slug, slug=slug, blocks=list(blocks))


async def test_a_header_and_footer_surround_every_published_page() -> None:
    menu = {
        "id": "menu1",
        "type": "site-menu",
        "props": {
            "items": [
                {"label": "About us", "url": "/pages/about"},
                {"label": "Elsewhere", "url": "/pages/other"},
            ]
        },
    }
    async with _site() as client:
        await _add(client, _page())
        plain = await client.get("/pages/about")
        assert "kp-site-header" not in plain.text
        await _add(
            client, _section("site-header", menu), _section("site-footer", _heading("Bottom"))
        )
        async with client.app.scope():
            from karu_pages.caching import bump_cache_generation

            await bump_cache_generation()
        shown = (await client.get("/pages/about")).text
        assert shown.index("kp-site-header") < shown.index("<main") < shown.index("kp-site-footer")
        assert 'href="/pages/about" aria-current="page"' in shown
        assert 'href="/pages/other">' in shown
        assert "Bottom" in shown


async def test_a_language_can_have_its_own_header() -> None:
    async with _site() as client:
        await _add(
            client,
            _page("about", "es"),
            _page("team", "fr"),
            _section("site-header", _heading("Everyone")),
            _section("site-header-es", _heading("Solo")),
        )
        assert "Solo" in (await client.get("/pages/about?locale=es")).text
        french = (await client.get("/pages/team?locale=fr")).text
        assert "Everyone" in french
        assert "Solo" not in french


async def test_a_form_in_the_footer_can_be_sent() -> None:
    form = {"id": "contact", "type": "form", "props": {}}
    async with _site() as client:
        await _add(client, _page(), _section("site-footer", form))
        sent = await client.post(
            "/pages/_forms/contact/about?locale=en",
            data={"name": "Ada", "email": "a@example.com", "message": "Hi"},
            headers={"origin": "http://localhost"},
        )
        sent.assert_status(303)


async def test_an_export_of_one_page_carries_the_header_of_its_language() -> None:
    async with _site() as client:
        await _add(
            client,
            _page(),
            _section("site-header"),
            _section("site-header-es"),
            _section("site-footer"),
        )
        async with client.app.scope():
            bundle = await export_bundle(slugs=["about"])
        assert [item["slug"] for item in bundle["synced_blocks"]] == ["site-footer", "site-header"]


async def test_the_list_offers_to_create_the_header_once() -> None:
    async with _site() as client:
        await create_user(client)
        await sign_in(client)
        listing = await client.get("/builder/synced-blocks")
        token = extract_meta_csrf(listing.text) if "csrf-token" in listing.text else None
        assert "Create site header" in listing.text
        if token is None:
            token = listing.text.split('name="_token" value="', 1)[1].split('"', 1)[0]
        created = await client.post(
            "/builder/synced-blocks/new",
            data={"_token": token, "name": "Site header", "slug": "site-header"},
        )
        created.assert_status(303)
        async with client.app.scope(), db.session(read_only=True) as session:
            header = (await session.scalars(sa.select(SyncedBlock))).one()
        assert [block["type"] for block in header.blocks] == ["site-menu"]
        again = (await client.get("/builder/synced-blocks")).text
        assert "Create site header" not in again
        assert "Create site footer" in again


async def test_an_import_as_drafts_puts_no_header_on_live_pages() -> None:
    bundle = {
        "format": "karu-pages",
        "version": 2,
        "pages": [],
        "synced_blocks": [
            {"slug": slug, "name": slug, "blocks": []}
            for slug in (
                "site-header",
                "site-footer-es",
                "site-header-zh-hant-tw",
                "site-header-promo-banner",
                "offer",
            )
        ],
    }
    async with _site() as client, client.app.scope():
        report = await import_bundle(bundle, status_policy="draft")
        assert report.synced_skipped == ("site-header", "site-footer-es", "site-header-zh-hant-tw")
        assert report.synced_created == ("site-header-promo-banner", "offer")


async def test_the_homepage_link_of_a_language_without_one_still_leads_somewhere() -> None:
    package = PagesPackage(can_edit=anyone, mount_homepage=True)
    async with _site(package) as client:
        home = _page("home")
        home.is_homepage = True
        await _add(client, home)
        moved = await client.get("/?locale=es")
        moved.assert_redirect("/?locale=en")
        (await client.get("/?locale=en")).assert_ok()
