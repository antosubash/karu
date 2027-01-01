"""The error page that Karu shows by itself, on each size of screen."""

from __future__ import annotations

import pytest
from browser_helpers import assert_mobile_first, import_playwright_async, launch_chromium

from karu import Options, Routes
from karu.brand import Brand
from karu.testing import live_server
from karu.web import Request, text
from karu.web.response import Response

pytestmark = pytest.mark.e2e


async def _home(request: Request) -> Response:
    return text("Home")


async def test_an_error_page_shows_the_kolam_and_the_way_home() -> None:
    playwright = import_playwright_async()
    options = Options(
        routes=Routes(web=lambda r: r.get("/", _home)),
        brand=Brand(name="International Veterinary Practice of Northstar"),
    )
    async with live_server(options) as server, playwright.async_playwright() as pw:
        browser = await launch_chromium(pw)
        page = await browser.new_page()
        for width, height in ((320, 640), (390, 844), (844, 390), (820, 1180), (1280, 800)):
            await page.set_viewport_size({"width": width, "height": height})
            await page.goto(f"{server.url}/missing")
            drawing, home = await page.evaluate(
                """() => {
                    const panel = document.querySelector("header");
                    return [
                        getComputedStyle(panel, "::after").maskImage,
                        document.querySelector("nav a").getBoundingClientRect().bottom,
                    ];
                }"""
            )
            assert "kolam" in drawing
            assert await page.evaluate("document.documentElement.scrollHeight") <= height
            assert home <= height, "the way home is on the first screen"
        await assert_mobile_first(page)
        await page.get_by_role("link", name="Back home").click()
        await playwright.expect(page.get_by_text("Home", exact=True)).to_be_visible()
        await browser.close()
