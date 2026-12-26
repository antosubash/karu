"""What visitors are given: preview links, canonical addresses and cached copies."""

from __future__ import annotations

import asyncio
import re

from karu import db
from markupsafe import Markup
from pages_app import Browser, app_options, create_user, extract_meta_csrf, sign_in

from karu_pages import BlockContext, Component, PagesPackage, anyone
from karu_pages.caching import bump_page_cache_generation
from karu_pages.models import Page


async def _editor(client: Browser) -> None:
    await create_user(client)
    await sign_in(client)


async def _add(client: Browser, page: Page) -> int:
    async with client.app.scope(), db.session() as session:
        session.add(page)
        await session.flush()
        return page.id


async def _headers(client: Browser, page_id: int) -> dict[str, str]:
    csrf = extract_meta_csrf((await client.get(f"/builder/{page_id}/edit")).text)
    return {"X-CSRF-Token": csrf, "Accept": "application/json"}


async def test_a_preview_link_opens_only_the_page_it_was_made_for() -> None:
    app = app_options(PagesPackage(can_edit=anyone))
    async with Browser(app) as client, client.refresh_database():
        await _editor(client)
        first = await _add(client, Page(title="First draft", slug="first"))
        headers = await _headers(client, first)
        made = await client.post(f"/builder/{first}/share-preview", json={}, headers=headers)
        link = made.assert_status(201).json()["url"]
        (await client.get(link)).assert_ok().assert_see("First draft")

        # The link follows the page through edits.
        await client.put(f"/builder/{first}", json={"title": "Renamed draft"}, headers=headers)
        (await client.get(link)).assert_ok().assert_see("Renamed draft")

        async with client.app.scope(), db.session() as session:
            page = await session.get(Page, first)
            assert page is not None
            await session.delete(page)
        second = Page(title="Second draft", slug="second")
        second.id = first
        await _add(client, second)

        (await client.get(link)).assert_status(404)


async def test_canonical_addresses_are_those_of_app_url() -> None:
    app = app_options(
        PagesPackage(can_edit=anyone, mount_homepage=True), APP_URL="https://example.com"
    )
    async with Browser(app) as client, client.refresh_database():
        await _add(client, Page(title="About", slug="about", status="published"))
        await _add(client, Page(title="Home", slug="home", status="published", is_homepage=True))

        for host in ("other.example.com:9999", "example.com"):
            page = await client.get("/pages/about", headers={"host": host})
            assert '<link rel="canonical" href="https://example.com/pages/about">' in page.text
            assert 'property="og:url" content="https://example.com/pages/about"' in page.text
            home = await client.get("/", headers={"host": host})
            assert '<link rel="canonical" href="https://example.com/">' in home.text
            sitemap = await client.get("/pages/sitemap.xml", headers={"host": host})
            assert set(re.findall("<loc>(.*?)</loc>", sitemap.text)) == {
                "https://example.com/pages/about",
                "https://example.com/",
            }


async def test_canonical_addresses_when_app_url_has_a_path() -> None:
    app = app_options(
        PagesPackage(can_edit=anyone, mount_homepage=True), APP_URL="https://example.com/site/"
    )
    async with Browser(app) as client, client.refresh_database():
        await _add(client, Page(title="About", slug="about", status="published"))
        await _add(client, Page(title="Home", slug="home", status="published", is_homepage=True))

        sitemap = await client.get("/pages/sitemap.xml")
        assert set(re.findall("<loc>(.*?)</loc>", sitemap.text)) == {
            "https://example.com/site/pages/about",
            "https://example.com/site/",
        }


async def test_a_page_changed_while_it_renders_is_not_kept() -> None:
    rendering, go_on = asyncio.Event(), asyncio.Event()

    async def wait(_ctx: BlockContext) -> Markup:
        rendering.set()
        await go_on.wait()
        return Markup("<p>slow</p>")

    package = PagesPackage(
        can_edit=anyone,
        components=(Component(type="slow", label="Slow", render=wait),),
        cache_ttl=300,
    )
    async with Browser(app_options(package)) as client, client.refresh_database():
        await _editor(client)
        blocks = [{"id": "s", "type": "slow", "props": {}}]
        for locale in ("en", "es"):
            rendering.clear()
            go_on.set()
            page_id = await _add(
                client,
                Page(title="Soon gone", slug="gone", locale=locale, status="published"),
            )
            headers = await _headers(client, page_id)
            async with client.app.scope(), db.session() as session:
                page = await session.get(Page, page_id)
                assert page is not None
                page.blocks = blocks
            go_on.clear()

            address = f"/pages/gone?locale={locale}"
            async with asyncio.TaskGroup() as tasks:
                visit = tasks.create_task(client.get(address))
                await rendering.wait()
                changes = {"noindex": True}
                saved = await client.put(f"/builder/{page_id}", json=changes, headers=headers)
                go_on.set()
            saved.assert_ok()
            assert "noindex" not in visit.result().assert_ok().text
            assert "noindex" in (await client.get(address)).assert_ok().text

            rendering.clear()
            go_on.clear()
            async with client.app.scope():
                await bump_page_cache_generation()
            async with asyncio.TaskGroup() as tasks:
                visit = tasks.create_task(client.get(address))
                await rendering.wait()
                await client.post(f"/builder/{page_id}/unpublish", headers=headers)
                go_on.set()
            visit.result().assert_ok()

            (await client.get(address)).assert_status(404)
