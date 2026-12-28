"""Scheduling in the editor is entered and shown in the app's zone, not the browser's."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
import sqlalchemy as sa
from browser_helpers import import_playwright_async, launch_chromium
from pages_app import PASSWORD, app_options, create_user

from karu.testing import live_server
from karu_pages import Page, PagesPackage, anyone


@pytest.mark.e2e
async def test_a_schedule_is_entered_in_the_apps_time_zone(tmp_path: Any) -> None:
    playwright = import_playwright_async()
    options = dataclasses.replace(
        app_options(
            PagesPackage(can_edit=anyone),
            DB_URL=f"sqlite+aiosqlite:///{tmp_path / 'pages.sqlite'}",
        ),
        configure=lambda c, _: dataclasses.replace(
            c, app=dataclasses.replace(c.app, timezone="Asia/Kolkata")
        ),
    )
    async with live_server(options) as server, playwright.async_playwright() as pw:
        async with server.app.scope():
            await server.app.migrator().run()
        await create_user(server)
        browser = await launch_chromium(pw)
        context = await browser.new_context(timezone_id="America/New_York")
        page = await context.new_page()
        expect = playwright.expect

        await page.goto(f"{server.url}/builder/login")
        await page.fill("#email", "ada@example.com")
        await page.fill("#password", PASSWORD)
        await page.click("button[type=submit]")
        await page.goto(f"{server.url}/builder/new")
        await page.fill("#title", "Launch")
        await page.click("main form button[type=submit]")

        await page.click("[data-tab=page]")
        await expect(page.locator("#kp-time-zone")).to_contain_text("Asia/Kolkata")
        await page.fill("#kp-page-publish-at", "2030-05-01T15:00")
        await page.click("#kp-save-btn")
        await expect(page.locator("#kp-save-state")).to_have_text("Saved")
        await expect(page.locator("#kp-schedule-pill")).to_contain_text("3:00")
        async with server.app.db.session(read_only=True) as session:
            stored = (await session.scalars(sa.select(Page))).one()
        assert stored.publish_at is not None
        assert (stored.publish_at.hour, stored.publish_at.minute) == (9, 30)

        await page.reload()
        await expect(page.locator("#kp-page-publish-at")).to_have_value("2030-05-01T15:00")
        await page.goto(f"{server.url}/builder")
        await expect(page.locator("main")).to_contain_text("2030-05-01 15:00 Asia/Kolkata")
        await browser.close()
