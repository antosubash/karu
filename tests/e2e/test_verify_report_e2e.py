"""Playwright mobile-first E2E tests for the ``karu.verify`` HTML report."""

from __future__ import annotations

from typing import Any

import pytest
from browser_helpers import assert_mobile_first

from karu.verify.report_html import render_html_report
from karu.verify.types import PageSnapshot, RouteSummary, VerifyReport

pytestmark = pytest.mark.e2e

# 1x1 transparent PNG (base64)
_TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


async def test_verify_html_report_is_mobile_first(
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    page, console_errors, page_errors = browser_page
    report = VerifyReport(
        routes=[
            RouteSummary(
                methods=("GET", "HEAD"),
                uri="/very/long/route/path/for/mobile/overflow/testing/{item_id}",
                name="items.show",
                stack="web",
                requires_auth=True,
                has_csrf=True,
            ),
        ],
        packages=["karu-admin", "karu-monitor"],
        snapshots=[
            PageSnapshot(
                path="/dashboard",
                actor="guest",
                status=200,
                title="Dashboard",
                desktop_png_b64=_TINY_PNG_B64,
                mobile_png_b64=_TINY_PNG_B64,
            )
        ],
    )
    report.add(
        "error",
        "browser-horizontal-overflow",
        "GET /very/long/route/path/for/mobile/overflow/testing/123 (mobile)",
        "Horizontal overflow of 48px at 390px viewport.",
    )
    html_doc = render_html_report(
        report, app_name="VeryLongUnbreakableApplicationNameForMobileTest"
    )

    await page.set_content(html_doc, wait_until="domcontentloaded")
    await assert_mobile_first(page, width=390, height=844)
    await assert_mobile_first(page, width=320, height=640)
    assert not console_errors
    assert not page_errors
