"""Starts the browser of the end-to-end tests, or skips them where there is none."""

from __future__ import annotations

import importlib
import os
from typing import Any

import pytest

__all__ = ["import_playwright_async", "is_ci", "launch_chromium"]


def is_ci() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def _is_missing_browser_error(exc: Exception) -> bool:
    lowered = str(exc).lower()
    return (
        "executable doesn't exist" in lowered
        or "please run the following command" in lowered
        or "cannot find" in lowered
    )


async def launch_chromium(pw: Any) -> Any:
    """Launch headless Chromium, falling back to system Chrome or skipping locally if absent."""
    try:
        return await pw.chromium.launch(headless=True)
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
