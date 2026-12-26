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
