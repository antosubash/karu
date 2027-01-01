"""A mail of Karu on small screens, as a mail app that keeps its HTML shows it."""

from __future__ import annotations

import pytest
from browser_helpers import assert_mobile_first, import_playwright_async, launch_chromium

from karu.brand import Brand
from karu.mail import notice_html


@pytest.mark.e2e
async def test_a_mail_fits_a_phone() -> None:
    mail = notice_html(
        "Confirm " + "W" * 80,
        "Please confirm your address " + "w" * 60 + "@example.org",
        "If you did not ask for it, ignore this mail.",
        button="Confirm my address",
        url="https://example.org/verify/8f2c?expires=1798812000&signature="
        + "0123456789abcdef" * 4,
        brand=Brand(name="Internationaloperationsportal" * 2),
    )
    async with import_playwright_async().async_playwright() as pw:
        browser = await launch_chromium(pw)
        page = await browser.new_page()
        await page.set_content(str(mail))
        for width, height in ((320, 640), (390, 844)):
            await assert_mobile_first(
                page, width=width, height=height, touch_selectors=("a >> nth=0",)
            )
        await browser.close()
