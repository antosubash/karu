"""Starts the browser of the end-to-end tests, or skips them where there is none."""

from __future__ import annotations

import asyncio
import importlib
import os
from typing import Any

import pytest

__all__ = [
    "COLORS_BEHIND_TEXT",
    "HEX_COLORS",
    "assert_mobile_first",
    "import_playwright_async",
    "is_ci",
    "launch_chromium",
    "under_a_notch",
    "until",
]

# The browser reports calculated colors in the color space they were mixed in.
_TO_HEX = """const hex = color => {
    const canvas = document.createElement("canvas").getContext("2d");
    canvas.fillStyle = color;
    canvas.fillRect(0, 0, 1, 1);
    const [red, green, blue] = canvas.getImageData(0, 0, 1, 1).data;
    return "#" + [red, green, blue].map(part => part.toString(16).padStart(2, "0")).join("");
  };"""

HEX_COLORS = f"""(element, names) => {{
  {_TO_HEX}
  return names.map(name => hex(getComputedStyle(element)[name]));
}}"""
"""Evaluate on a locator with names of CSS properties, for their colors as ``#rrggbb``."""

COLORS_BEHIND_TEXT = f"""element => {{
  {_TO_HEX}
  let box = element;
  while (getComputedStyle(box).backgroundColor === "rgba(0, 0, 0, 0)") box = box.parentElement;
  return [hex(getComputedStyle(element).color), hex(getComputedStyle(box).backgroundColor)];
}}"""
"""Evaluate on a locator, for the color of its text and the one behind it."""


async def under_a_notch(page: Any, **insets: int) -> None:
    """Give the screen safe areas (``top=47``, ``left=47``, ...), as an installed app has."""
    session = await page.context.new_cdp_session(page)
    await session.send("Emulation.setSafeAreaInsetsOverride", {"insets": insets})


def is_ci() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def _is_missing_browser_error(exc: Exception) -> bool:
    lowered = str(exc).lower()
    return (
        "executable doesn't exist" in lowered
        or "please run the following command" in lowered
        or "cannot find" in lowered
    )


async def launch_chromium(pw: Any, *, channel: str | None = None) -> Any:
    """Launch headless Chromium, falling back to system Chrome or skipping locally if absent.

    The default is Playwright's small headless shell. It denies every permission for
    notifications, so their tests need ``channel="chromium"``, the whole browser.
    """
    try:
        return await pw.chromium.launch(headless=True, channel=channel)
    except Exception as bundled_err:
        try:
            return await pw.chromium.launch(headless=True, channel="chrome")
        except Exception:
            if is_ci() or not _is_missing_browser_error(bundled_err):
                raise bundled_err from None
            first_line = str(bundled_err).splitlines()[0] if str(bundled_err) else str(bundled_err)
            pytest.skip(f"Playwright Chromium executable not installed: {first_line}")


def import_playwright_async() -> Any:
    try:
        return importlib.import_module("playwright.async_api")
    except ImportError as exc:
        if is_ci():
            pytest.fail(f"playwright.async_api is required in CI: {exc}")
        pytest.skip(f"playwright not installed: {exc}")


# Give the page another accent color, as a Brand would, and return the background of the button.
BUTTON_WITH_ANOTHER_ACCENT = """button => {
  button.style.transition = "none";
  document.documentElement.style.setProperty("--karu-accent", "rgb(153, 0, 0)");
  return getComputedStyle(button).backgroundColor;
}"""


async def until(page: Any, expression: str) -> None:
    """Wait until the promise of ``expression`` resolves to true.

    ``page.wait_for_function()`` stops at the promise itself, whatever it resolves to.
    """
    async with asyncio.timeout(10):
        while not await page.evaluate(expression):
            await asyncio.sleep(0.05)


async def assert_mobile_first(
    page: Any,
    *,
    width: int = 390,
    height: int = 844,
    touch_selectors: tuple[str, ...] = (),
) -> None:
    """Assert mobile-first layout invariants on the current Playwright ``page``.

    Resizes to a phone viewport (default ``390x844``), verifies a responsive
    ``<meta name="viewport" content="...width=device-width...">`` tag and zero horizontal
    overflow, and optionally verifies that primary interactive controls meet the ``44px``
    minimum touch-target height.
    """
    await page.set_viewport_size({"width": width, "height": height})
    has_viewport = await page.evaluate(
        """() => {
            const meta = document.querySelector('meta[name="viewport" i]');
            if (!meta) return false;
            const content = (meta.getAttribute("content") || "").toLowerCase();
            return /(?:^|[\\s,;])width\\s*=\\s*device-width(?=$|[\\s,;])/.test(content);
        }"""
    )
    assert has_viewport, (
        'Missing responsive <meta name="viewport" content="width=device-width, ...">'
    )
    scroll_width = int(await page.evaluate("document.documentElement.scrollWidth"))
    assert scroll_width <= width, (
        f"Horizontal overflow at {width}x{height}: scrollWidth={scroll_width}px"
    )
    for selector in touch_selectors:
        box = await page.locator(selector).first.bounding_box()
        assert box is not None, f"Touch target not visible: {selector}"
        assert box["height"] >= 44, (
            f"Touch target {selector!r} height {box['height']}px is below 44px minimum"
        )


async def assert_error_page(page: Any, address: str) -> None:
    """Open ``address``, which doesn't exist, on each size of screen.

    The kolam is on the panel, and the way home is on the first screen.
    """
    await page.goto(address)
    for width, height in ((320, 640), (390, 844), (844, 390), (820, 1180), (1280, 800)):
        await assert_mobile_first(page, width=width, height=height)
        masks, home, end = await page.evaluate(
            """() => {
                const panel = document.querySelector("header");
                const drawings = [getComputedStyle(panel, "::after"),
                    ...[...panel.children].map(part => getComputedStyle(part))];
                const home = [...document.querySelectorAll("main a")]
                    .find(link => link.getAttribute("href") === "/");
                return [drawings.map(drawing => drawing.maskImage).join(),
                    home.getBoundingClientRect().bottom, document.documentElement.scrollHeight];
            }"""
        )
        assert "kolam" in masks
        assert home <= height, f"The way home is below the first screen at {width}x{height}"
        assert end <= height, f"The error page scrolls at {width}x{height}"
