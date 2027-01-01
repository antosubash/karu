"""Optional Playwright browser verification: console/network/image/overflow checks + screenshots."""

from __future__ import annotations

import base64
import contextlib
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from karu.verify.types import PageSnapshot, VerifyReport

if TYPE_CHECKING:
    from karu.app import App

__all__ = ["DESKTOP_VIEWPORT", "MOBILE_VIEWPORT", "run_browser_checks"]

DESKTOP_VIEWPORT: dict[str, int] = {"width": 1280, "height": 800}
MOBILE_VIEWPORT: dict[str, int] = {"width": 390, "height": 844}
_NAV_TIMEOUT_MS = 10_000
_IDLE_TIMEOUT_MS = 2_000

_BROKEN_IMAGES_JS = """() => Array.from(document.images)
  .filter(img => !img.complete || img.naturalWidth === 0)
  .map(img => img.getAttribute("src") || img.src || "(unnamed image)")"""

_OVERFLOW_JS = """() => Math.max(0, Math.round(
  document.documentElement.scrollWidth - window.innerWidth
))"""

_HAS_RESPONSIVE_VIEWPORT_JS = """() => {
  const meta = document.querySelector('meta[name="viewport" i]');
  if (!meta) return false;
  const content = (meta.getAttribute("content") || "").toLowerCase();
  return /(?:^|[\\s,;])width\\s*=\\s*device-width(?=$|[\\s,;])/.test(content);
}"""


def _attach_page_listeners(
    page: Any,
    base_origin: str,
    console_errors: list[str],
    page_errors: list[str],
    network_errors: list[str],
) -> None:
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
    )
    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
    page.on(
        "requestfailed",
        lambda req: (
            network_errors.append(
                f"{req.method} {urlparse(req.url).path} ({req.failure or 'failed'})"
            )
            if urlparse(req.url).netloc == base_origin
            else None
        ),
    )
    page.on(
        "response",
        lambda res: (
            network_errors.append(f"{res.status} {urlparse(res.url).path}")
            if res.status >= 400 and urlparse(res.url).netloc == base_origin
            else None
        ),
    )


async def _launch_chromium(pw: Any) -> Any:
    """Launch Playwright's headless Chromium, falling back to system Chrome if needed."""
    try:
        return await pw.chromium.launch(headless=True)
    except Exception as first_exc:
        try:
            return await pw.chromium.launch(headless=True, channel="chrome")
        except Exception:
            raise first_exc from None


async def _capture_page(
    browser: Any,
    base_url: str,
    path: str,
    report: VerifyReport,
) -> PageSnapshot:
    """Visit ``path`` at desktop and mobile viewports and collect diagnostics + PNGs."""
    base_origin = urlparse(base_url).netloc
    console_errors: list[str] = []
    page_errors: list[str] = []
    network_errors: list[str] = []
    broken_images: list[str] = []
    status = 0
    title = ""
    has_responsive_viewport = True

    desktop_ctx = await browser.new_context(viewport=DESKTOP_VIEWPORT)
    try:
        page = await desktop_ctx.new_page()
        _attach_page_listeners(page, base_origin, console_errors, page_errors, network_errors)

        url = f"{base_url.rstrip('/')}{path}"
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=_NAV_TIMEOUT_MS)
        status = resp.status if resp is not None else 0
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("networkidle", timeout=_IDLE_TIMEOUT_MS)
        title = await page.title()
        found_broken = await page.evaluate(_BROKEN_IMAGES_JS)
        if isinstance(found_broken, list):
            broken_images.extend(str(src) for src in found_broken)
        desktop_overflow = int(await page.evaluate(_OVERFLOW_JS) or 0)
        desktop_bytes = await page.screenshot(full_page=True, type="png")
        desktop_b64 = base64.b64encode(desktop_bytes).decode("ascii")
    finally:
        await desktop_ctx.close()

    mobile_ctx = await browser.new_context(viewport=MOBILE_VIEWPORT)
    try:
        mpage = await mobile_ctx.new_page()
        _attach_page_listeners(mpage, base_origin, console_errors, page_errors, network_errors)
        url = f"{base_url.rstrip('/')}{path}"
        await mpage.goto(url, wait_until="domcontentloaded", timeout=_NAV_TIMEOUT_MS)
        with contextlib.suppress(Exception):
            await mpage.wait_for_load_state("networkidle", timeout=_IDLE_TIMEOUT_MS)
        found_mobile_broken = await mpage.evaluate(_BROKEN_IMAGES_JS)
        if isinstance(found_mobile_broken, list):
            broken_images.extend(str(src) for src in found_mobile_broken)
        has_responsive_viewport = bool(await mpage.evaluate(_HAS_RESPONSIVE_VIEWPORT_JS))
        mobile_overflow = int(await mpage.evaluate(_OVERFLOW_JS) or 0)
        mobile_bytes = await mpage.screenshot(full_page=True, type="png")
        mobile_b64 = base64.b64encode(mobile_bytes).decode("ascii")
    finally:
        await mobile_ctx.close()

    snapshot = PageSnapshot(
        path=path,
        actor="guest",
        status=status,
        title=title,
        desktop_png_b64=desktop_b64,
        mobile_png_b64=mobile_b64,
        console_errors=tuple(dict.fromkeys(console_errors)),
        page_errors=tuple(dict.fromkeys(page_errors)),
        network_errors=tuple(dict.fromkeys(network_errors)),
        broken_images=tuple(dict.fromkeys(broken_images)),
        desktop_overflow_px=desktop_overflow,
        mobile_overflow_px=mobile_overflow,
    )

    for err in snapshot.console_errors:
        report.add("error", "browser-console-error", f"GET {path}", err)
    for err in snapshot.page_errors:
        report.add("error", "browser-page-error", f"GET {path}", err)
    for err in snapshot.network_errors:
        report.add("error", "browser-network-error", f"GET {path}", err)
    for src in snapshot.broken_images:
        report.add("error", "browser-broken-image", f"GET {path}", f"Broken image: {src}")
    if not has_responsive_viewport:
        report.add(
            "error",
            "browser-missing-viewport",
            f"GET {path} (mobile)",
            'Missing responsive <meta name="viewport" '
            'content="width=device-width, initial-scale=1"> tag.',
        )
    if desktop_overflow > 1:
        report.add(
            "warn",
            "browser-horizontal-overflow",
            f"GET {path} (desktop)",
            f"Horizontal overflow of {desktop_overflow}px at 1280px viewport.",
        )
    if mobile_overflow > 1:
        report.add(
            "error",
            "browser-horizontal-overflow",
            f"GET {path} (mobile)",
            f"Horizontal overflow of {mobile_overflow}px at 390px viewport.",
        )

    return snapshot


async def run_browser_checks(
    app: App,
    paths: Sequence[str],
    report: VerifyReport,
) -> None:
    """Serve ``app`` on loopback and verify ``paths`` in headless Chromium via Playwright."""
    unique_paths = list(dict.fromkeys(paths))
    if not unique_paths:
        return
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        report.add(
            "error",
            "browser-unavailable",
            "--browser",
            "Playwright is not installed. Run `uv add --dev playwright && "
            "uv run playwright install chromium`.",
        )
        return

    from karu.console._serve import serve_in_background, url_host

    async with serve_in_background(app, host="127.0.0.1", port=0, lifespan="off") as bound_port:
        base_url = f"http://{url_host('127.0.0.1')}:{bound_port}"
        async with async_playwright() as pw:
            try:
                browser = await _launch_chromium(pw)
            except Exception as exc:
                report.add(
                    "error",
                    "browser-unavailable",
                    "--browser",
                    f"Could not launch Chromium ({exc}). Run `uv run playwright install chromium`.",
                )
                return
            try:
                for path in unique_paths:
                    report.checks_run += 1
                    try:
                        snapshot = await _capture_page(browser, base_url, path, report)
                    except Exception as exc:
                        report.add(
                            "error",
                            "browser-error",
                            f"GET {path}",
                            f"{type(exc).__name__}: {exc}",
                        )
                    else:
                        report.snapshots.append(snapshot)
            finally:
                await browser.close()
