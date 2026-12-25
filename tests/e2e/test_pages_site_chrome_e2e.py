"""An editor gives the site a header and visitors can use it on a phone."""

from __future__ import annotations

from typing import Any

import pytest
from browser_helpers import import_playwright_async, launch_chromium
from pages_app import PASSWORD, app_options, create_user

from karu.testing import live_server
from karu_pages import PagesPackage, anyone


@pytest.mark.e2e
async def test_a_header_made_in_the_builder_shows_on_published_pages(tmp_path: Any) -> None:
    playwright = import_playwright_async()
    options = app_options(
        PagesPackage(can_edit=anyone),
        DB_URL=f"sqlite+aiosqlite:///{tmp_path / 'pages.sqlite'}",
    )
    async with live_server(options) as server, playwright.async_playwright() as pw:
        async with server.app.scope():
            await server.app.migrator().run()
        await create_user(server)
        browser = await launch_chromium(pw)
        page = await (await browser.new_context(viewport={"width": 390, "height": 844})).new_page()
        expect = playwright.expect

        await page.goto(f"{server.url}/builder/login")
        await page.fill("#email", "ada@example.com")
        await page.fill("#password", PASSWORD)
        await page.click("button[type=submit]")
        await page.goto(f"{server.url}/builder/synced-blocks")
        await page.get_by_role("button", name="Create site header").click()
        await expect(page.locator("[data-block-type=menu]")).to_contain_text("Home")

        await page.goto(f"{server.url}/builder/new")
        await page.fill("#title", "About")
        await page.click("main form button[type=submit]")
        await page.click("#kp-publish-btn")
        await expect(page.locator("#kp-publish-btn")).to_have_text("Unpublish")

        await page.goto(f"{server.url}/pages/about")
        await expect(page.locator(".kp-site-header nav a").first).to_be_visible()
        assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        await browser.close()
