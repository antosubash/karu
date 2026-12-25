"""The look of a new `karu new --ssr` app in a real browser."""

from __future__ import annotations

import asyncio
import os
import socket
import sys
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import httpx2
import pytest

from karu.scaffold import scaffold_app

type BrowserPage = tuple[Any, list[str], list[str]]

_CONTROLS = """
<label><input id="box" type="checkbox"> Remember me</label>
<label><input id="choice" type="radio"> 9:00</label>
"""

_LINKS = """
<a id="link" class="button" href="#">Book</a> <button id="submit">Save</button>
<button id="plain" class="plain">Plain</button>
<label id="label" class="plain"><input type="checkbox"> Mine</label>
"""


@pytest.fixture
async def ssr_app(tmp_path: Path) -> AsyncGenerator[str]:
    """Serve a new app the way its README says."""
    target = scaffold_app("clinic", dest_dir=tmp_path, ssr=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_", "DB_"))}
    process = await asyncio.create_subprocess_exec(
        sys.executable, "main.py", "serve", f"--port={port}",
        cwd=target, env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    url = f"http://127.0.0.1:{port}"
    try:
        async with asyncio.timeout(30), httpx2.AsyncClient() as http:
            while True:
                try:
                    (await http.get(f"{url}/up")).raise_for_status()
                    break
                except httpx2.TransportError:
                    assert process.returncode is None, "the app stopped"
                    await asyncio.sleep(0.1)
        yield url
    finally:
        if process.returncode is None:
            process.terminate()
        await process.wait()


@pytest.mark.e2e
async def test_a_new_app_fits_a_phone(ssr_app: str, browser_page: BrowserPage) -> None:
    page, _, page_errors = browser_page
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto(ssr_app)

    for selector in ("h1", ".card", ".brand"):
        box = await page.locator(selector).bounding_box()
        assert box["x"] >= 16, selector
        assert box["x"] + box["width"] <= 390 - 16, selector
    assert await page.evaluate("document.documentElement.scrollWidth") == 390

    await page.locator("form").evaluate(
        "(form, html) => form.insertAdjacentHTML('beforeend', html)", _CONTROLS
    )
    for selector in ("#box", "#choice"):
        control = await page.locator(selector).bounding_box()
        label = await page.locator(f"label:has({selector})").bounding_box()
        assert control["width"] < 24, selector
        assert control["height"] < 24, selector
        assert label["height"] >= 44, selector
    assert (await page.locator("button").bounding_box())["height"] >= 44
    assert not page_errors


@pytest.mark.e2e
async def test_an_error_is_shown_at_its_field(ssr_app: str, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    await page.goto(ssr_app)
    field = page.get_by_label("Your name")
    border = "node => getComputedStyle(node).borderTopColor"
    before = await field.evaluate(border)
    await page.get_by_role("button", name="Say hello").click()
    await page.locator("#name-error").wait_for()
    assert await field.get_attribute("aria-describedby") == "name-error"
    assert await field.evaluate(border) != before

    await field.fill("Ada")
    await page.get_by_role("button", name="Say hello").click()
    await page.get_by_role("status").get_by_text("Hello Ada!").wait_for()


@pytest.mark.e2e
async def test_link_buttons_and_the_apps_own_classes(
    ssr_app: str, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    await page.goto(ssr_app)
    await page.add_style_tag(content=".plain { background: rgb(1, 2, 3); display: inline; }")
    await page.locator("main").evaluate("(main, html) => { main.innerHTML = html; }", _LINKS)

    style = "(node, name) => getComputedStyle(node)[name]"
    link = page.locator("#link")
    submit = page.locator("#submit")
    for name in ("color", "backgroundColor"):
        assert await link.evaluate(style, name) == await submit.evaluate(style, name)
    plain = page.locator("#plain")
    await plain.hover()
    assert await plain.evaluate(style, "backgroundColor") == "rgb(1, 2, 3)"
    assert await page.locator("#label").evaluate(style, "display") == "inline"
