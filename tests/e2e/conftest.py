"""A real browser for the end-to-end tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest
from browser_helpers import import_playwright_async, launch_chromium


@pytest.fixture
async def browser_page() -> AsyncGenerator[tuple[Any, list[str], list[str]]]:
    """Yield a real headless Chromium page along with collected console/page errors."""
    playwright_async = import_playwright_async()
    async with playwright_async.async_playwright() as pw:
        browser = await launch_chromium(pw)
        context = await browser.new_context()
        page = await context.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            yield page, console_errors, page_errors
        finally:
            await context.close()
            await browser.close()
