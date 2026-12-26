"""Real-browser tests of the page builder's editor, which must never lose an editor's work."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from browser_helpers import COLORS_BEHIND_TEXT, import_playwright_async, launch_chromium
from pages_app import PASSWORD, app_options, create_user

from karu.brand import Brand, ColorPair, ThemeTokens, contrast_ratio
from karu.testing import live_server
from karu_pages import Component, PagesPackage, Prop, anyone

STARS = Component(
    type="testimonial",
    label="Testimonial",
    props=(Prop("stars", "Stars", kind="number", default=4, min_value=1, max_value=5),),
    render=lambda ctx: f"stars {ctx.props['stars']}",
)


async def _sign_in(page: Any) -> None:
    await page.fill("#email", "ada@example.com")
    await page.fill("#password", PASSWORD)
    await page.click("button[type=submit]")


@pytest.mark.e2e
async def test_editor_keeps_work_through_refused_values_sign_out_and_reload(tmp_path: Any) -> None:
    playwright = import_playwright_async()
    options = app_options(
        PagesPackage(can_edit=anyone, components=(STARS,)),
        DB_URL=f"sqlite+aiosqlite:///{tmp_path / 'pages.sqlite'}",
    )
    async with live_server(options) as server, playwright.async_playwright() as pw:
        async with server.app.scope():
            await server.app.migrator().run()
        await create_user(server)
        browser = await launch_chromium(pw)
        context = await browser.new_context()
        page = await context.new_page()
        expect = playwright.expect
        blocks = page.locator(".kp-canvas-block")
        saved = page.locator("#kp-save-state")

        await page.goto(f"{server.url}/builder/login")
        await _sign_in(page)
        await page.goto(f"{server.url}/builder/new")
        await page.fill("#title", "Home")
        await page.fill("#slug", "home")
        await page.fill("#description", "Home page")
        await page.click("main form button[type=submit]")

        # A refused number is shown on its block, and blocks added meanwhile are still drawn.
        await page.click("[data-palette-type=testimonial]")
        await page.fill("#kp-prop-stars", "99")
        await expect(page.locator("#kp-tab-block .kp-field-error")).to_contain_text("at most 5")
        await page.click("[data-palette-type=heading]")
        await expect(blocks).to_have_count(2)
        await page.click("#kp-save-btn")
        await expect(page.locator("#kp-error-banner")).to_contain_text("Testimonial")
        await expect(page.locator("#kp-prop-stars")).to_have_value("99")
        await page.fill("#kp-prop-stars", "3")
        await expect(page.locator(".kp-has-error")).to_have_count(0)
        await page.click("#kp-save-btn")
        await expect(saved).to_have_text("Saved")

        # Backspace on a toolbar button deletes nothing; a focused block can be selected.
        await blocks.nth(1).focus()
        await page.keyboard.press("Enter")
        await page.focus("#kp-save-btn")
        await page.keyboard.press("Backspace")
        await expect(blocks).to_have_count(2)

        # Delete removes the block that has the focus, not the one selected earlier.
        await page.click("[data-palette-type=divider]")
        await expect(blocks).to_have_count(3)
        await blocks.nth(0).click()
        await blocks.nth(2).focus()
        await page.keyboard.press("Delete")
        await expect(blocks).to_have_count(2)
        await expect(page.locator(".kp-canvas-block[data-block-type=testimonial]")).to_have_count(1)

        # Nothing can be edited while a snapshot is restored, so no edit is dropped.
        held: list[Any] = []
        await page.route("**/restore", lambda route: held.append(route))
        await page.click("[data-tab=history]")
        page.once("dialog", lambda dialog: dialog.accept())
        await page.locator(".kp-history-btns button").first.click()
        await expect(page.locator("#kp-editor")).to_have_js_property("inert", True)
        await page.keyboard.press("Control+v")
        while not held:
            await page.wait_for_timeout(20)
        await held[0].abort()
        await page.unroute("**/restore")
        await expect(page.locator("#kp-editor")).to_have_js_property("inert", False)

        # Signed out: sign in in another tab, then the same edits are saved.
        await page.click("[data-palette-type=divider]")
        await expect(blocks).to_have_count(3)
        await context.clear_cookies()
        await page.click("#kp-save-btn")
        await expect(page.locator("#kp-session-banner")).to_be_visible()
        async with context.expect_page() as opened:
            await page.click("#kp-session-signin")
        other = await opened.value
        await _sign_in(other)
        await other.wait_for_url(f"{server.url}/builder")
        await other.close()
        await page.click("#kp-session-retry")
        await expect(saved).to_have_text("Saved")

        # A reload before saving offers the unsaved work back.
        await page.click("[data-palette-type=text]")
        await expect(blocks).to_have_count(4)
        page.on("dialog", lambda dialog: dialog.accept())
        await page.reload()
        await expect(blocks).to_have_count(3)
        # The question can be answered with the keyboard alone.
        await expect(page.locator("#kp-draft-restore")).to_be_focused()
        await page.keyboard.press("Enter")
        await expect(blocks).to_have_count(4)

        # Once published, an unsaved edit turns "Unpublish" into what a click would do.
        publish = page.locator("#kp-publish-btn")
        await publish.click()
        await expect(publish).to_have_text("Unpublish")
        # A setting is no "unpublished change" to the server: the click must still publish.
        await page.click("[data-tab=page]")
        await page.check("#kp-page-noindex")
        await expect(publish).to_have_text("Publish changes")
        await publish.click()
        await expect(publish).to_have_text("Unpublish")
        await expect(page.locator("#kp-status-pill")).to_have_text("Published")
        await page.click("[data-tab=block]")
        await page.click("[data-palette-type=divider]")
        await expect(publish).to_have_text("Publish changes")
        await page.keyboard.press("Control+z")

        # On a phone every control stays on screen.
        await page.set_viewport_size({"width": 390, "height": 800})
        assert await page.evaluate("document.documentElement.scrollWidth") <= 390
        await expect(page.locator("#kp-publish-btn")).to_be_in_viewport()
        await page.click("[data-drawer=palette]")
        await page.click("[data-palette-type=heading]")
        await expect(page.locator("#kp-palette")).to_be_hidden()
        await expect(blocks).to_have_count(5)
        await browser.close()


@pytest.mark.e2e
@pytest.mark.parametrize(
    ("mode", "accent"), [("light", "rgb(153, 0, 0)"), ("dark", "rgb(255, 153, 153)")]
)
async def test_the_brand_reaches_the_editor(tmp_path: Any, mode: Any, accent: str) -> None:
    playwright = import_playwright_async()
    brand = Brand(
        name="Bakery",
        favicon="/static/bread.svg",
        tokens=ThemeTokens(
            accent=ColorPair("#990000", "#ff9999"), on_accent=ColorPair("#ffffff", "#220000")
        ),
    )
    options = replace(
        app_options(
            PagesPackage(can_edit=anyone), DB_URL=f"sqlite+aiosqlite:///{tmp_path / 'p.sqlite'}"
        ),
        brand=brand,
    )
    async with live_server(options) as server, playwright.async_playwright() as pw:
        async with server.app.scope():
            await server.app.migrator().run()
        await create_user(server)
        browser = await launch_chromium(pw)
        page = await browser.new_page(
            color_scheme=mode, viewport={"width": 390, "height": 800}, has_touch=True
        )

        async def style(selector: str, name: str) -> str:
            script = "(e, name) => getComputedStyle(e)[name]"
            return await page.locator(selector).first.evaluate(script, name)

        await page.goto(f"{server.url}/builder/login")
        assert await style("button[type=submit]", "backgroundColor") == accent
        assert await page.locator("link[rel=icon]").get_attribute("href") == "/static/bread.svg"
        assert await style("#email", "fontSize") == "16px"  # smaller text makes iPhones zoom in
        box = await page.locator("#email").bounding_box()
        assert box is not None and box["height"] >= 44
        await _sign_in(page)
        await page.goto(f"{server.url}/builder/new")
        await page.fill("#title", "Home")
        await page.fill("#slug", "!!!")
        await page.click("main form button[type=submit]")
        await page.wait_for_selector("#slug-error")
        assert await page.locator("#slug").get_attribute("aria-describedby") == "slug-error"
        await page.fill("#slug", "home")
        await page.click("main form button[type=submit]")

        await page.wait_for_selector("#kp-publish-btn")
        assert await style("#kp-publish-btn", "backgroundColor") == accent
        for part in ("#kp-publish-btn", "#kp-status-pill", ".kp-tab-btn.is-active"):
            text, back = await page.locator(part).evaluate(COLORS_BEHIND_TEXT)
            assert contrast_ratio(text, back) >= 4.5, part
        await page.emulate_media(forced_colors="active")
        shown = await style(".kp-tab-btn.is-active", "borderBottomColor")
        assert shown != await style(".kp-tab-btn:not(.is-active)", "borderBottomColor")
        await page.emulate_media(forced_colors="none")
        await page.evaluate(
            "document.getElementById('kp-media-modal').classList.remove('kp-hidden')"
        )
        assert await style("#kp-media-modal .kp-modal-card", "backgroundColor") not in (
            "rgba(0, 0, 0, 0)",
            "transparent",
        )
        await browser.close()
