"""Browser E2E tests for the SiteLock unlock page on mobile and desktop viewports."""

from __future__ import annotations

import pytest
from browser_helpers import assert_mobile_first, import_playwright_async, launch_chromium

from karu import Options, Routes
from karu.brand import Brand
from karu.middleware import SiteLock
from karu.testing import live_server
from karu.web import Request, text
from karu.web.response import Response

pytestmark = pytest.mark.e2e


async def _dashboard(request: Request) -> Response:
    return text("Staging dashboard ready")


async def test_site_lock_unlock_page_mobile_first_and_unlocks_browser() -> None:
    playwright = import_playwright_async()
    options = Options(
        routes=Routes(web=lambda r: r.get("/dashboard", _dashboard)),
        middleware=lambda s: s.global_.prepend(
            SiteLock(password="preview-secret", message="Enter the staging password.")
        ),
        brand=Brand(name="International Veterinary Practice of Northstar"),
    )
    async with live_server(options) as server, playwright.async_playwright() as pw:
        browser = await launch_chromium(pw)
        page = await browser.new_page()

        resp = await page.goto(f"{server.url}/dashboard")
        assert resp is not None and resp.status == 403

        # Check mobile-first invariants and touch targets across phone, tablet, and desktop.
        for width, height in ((320, 640), (390, 844), (1280, 800)):
            await assert_mobile_first(
                page,
                width=width,
                height=height,
                touch_selectors=('input[name="password"]', 'button[type="submit"]'),
            )

        # Wrong password shows inline error alert with aria-invalid.
        await page.fill('input[name="password"]', "wrong-pass")
        await page.click('button[type="submit"]')
        await playwright.expect(page.locator('[role="alert"]')).to_be_visible()
        await playwright.expect(page.locator('input[name="password"]')).to_have_attribute(
            "aria-invalid", "true"
        )

        # Correct password unlocks and redirects to the original /dashboard URL.
        await page.fill('input[name="password"]', "preview-secret")
        await page.click('button[type="submit"]')
        await playwright.expect(page.get_by_text("Staging dashboard ready")).to_be_visible()
        assert page.url == f"{server.url}/dashboard"
        await browser.close()
