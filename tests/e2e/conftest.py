"""A real browser for the end-to-end tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from browser_helpers import import_playwright_async, launch_chromium

type _Page = tuple[Any, list[str], list[str]]


@pytest.fixture
async def browser_page() -> AsyncGenerator[_Page]:
    """Yield a real headless Chromium page along with collected console/page errors."""
    async with _open_page() as page:
        yield page


@pytest.fixture
async def notifying_page() -> AsyncGenerator[_Page]:
    """Yield the same as ``browser_page``, in a browser that can show notifications."""
    async with _open_page(channel="chromium") as page:
        yield page


@asynccontextmanager
async def _open_page(channel: str | None = None) -> AsyncGenerator[_Page]:
    playwright_async = import_playwright_async()
    async with playwright_async.async_playwright() as pw:
        browser = await launch_chromium(pw, channel=channel)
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
