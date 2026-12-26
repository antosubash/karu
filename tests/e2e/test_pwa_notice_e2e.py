"""The notice about forms that wait for a connection, and their list."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from pwa_helpers import LoginRoutes, People

from karu import Options, Routes
from karu._internal.errors import ValidationError
from karu.pwa import PWA
from karu.routing import Router
from karu.testing import LiveServer, live_server
from karu.view import view
from karu.web import Request, Response, redirect

pytestmark = pytest.mark.e2e

type BrowserPage = tuple[Any, list[str], list[str]]

_FORM = """<!doctype html><html lang="en"><head><title>Order</title>
<link rel="stylesheet" href="{{ theme_stylesheet() }}">
{{ pwa_head() }}</head><body>
<form method="post" action="/orders" data-pwa-queue="New order">{{ csrf_field() }}
<input type="hidden" name="version" value="7">
<label>Item <input name="item" required></label>
<fieldset><legend>Size</legend>
<label><input type="radio" name="size" value="s"> Small</label>
<label><input type="radio" name="size" value="l"> Large</label></fieldset>
<label>Delivery <select name="how"><option value="1">Pick up</option>
<option value="2">By post</option></select></label>
<fieldset disabled><label>Not sent <input name="off" value="x"></label></fieldset>
<input type="submit" value="Order"></form>
{% if own %}<div data-pwa-queue-status="waiting" hidden>The page says it</div>
<a data-pwa-queue-open hidden>My forms</a>{% endif %}</body></html>"""

# That of Karu's own packages. Playwright itself needs the "eval".
_CSP = "default-src 'self'; style-src 'self'; script-src 'self' 'unsafe-eval'"


class _Shop:
    def __init__(self) -> None:
        self.got: list[str] = []
        self.sold_out = {"tea"}

    async def show(self, request: Request) -> Response:
        page = view("form", {"own": "own" in request.query_params})
        return page.with_header("Content-Security-Policy", _CSP)

    async def store(self, request: Request) -> Response:
        item = str((await request.form())["item"])
        if item in self.sold_out:
            raise ValidationError({"item": [f"There is no {item} left."]})
        self.got.append(item)
        return redirect("/form")


@contextlib.asynccontextmanager
async def _site(
    tmp_path: Path, page: Any, shop: _Shop, pwa: PWA | None = None
) -> AsyncGenerator[LiveServer]:
    (tmp_path / "form.html").write_text(_FORM, encoding="utf-8")

    def add(group: Router) -> None:
        group.get("/form", shop.show)
        group.post("/orders", shop.store)

    options = Options(
        pwa=pwa or PWA(),
        users=People(),
        views_path=str(tmp_path),
        routes=Routes(web=LoginRoutes(add)),
    )
    async with live_server(options) as server:
        await page.goto(f"{server.url}/form")
        await page.wait_for_function("navigator.serviceWorker.controller !== null")
        yield server


async def _order_offline(page: Any, item: str) -> None:
    await page.context.set_offline(True)
    await page.get_by_label("Item").fill(item)
    await page.get_by_label("Large").check()
    await page.get_by_role("button", name="Order", exact=True).click()


async def test_the_notice_tells_and_the_list_shows_what_waits(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, page_errors = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop):
        assert await page.locator("[data-karu-pwa-notice] .notice").is_hidden()
        await _order_offline(page, "<b>milk</b>")
        notice = page.get_by_text("Saved on this device. It is sent when you are online again.")
        await notice.wait_for()
        height = await page.evaluate(
            "getComputedStyle(document.documentElement).getPropertyValue('--karu-pwa-notice')"
        )
        assert height.endswith("px")

        await page.get_by_role("button", name="Show").click()
        listed = page.get_by_role("dialog", name="Saved on this device")
        await listed.get_by_role("heading", name="New order").wait_for()
        await listed.get_by_text("What you typed").click()
        # As the person saw it: no hidden field, and the words of a choice instead of its value.
        assert await listed.locator("dt, dd").all_inner_texts() == [
            *("Item", "<b>milk</b>"),
            *("Size", "Large"),
            *("Delivery", "Pick up"),
        ]
        await listed.get_by_role("button", name="Close").click()
        assert await listed.is_hidden()

        await page.context.set_offline(False)
        await page.get_by_text("What you saved offline is sent.").wait_for()
        assert shop.got == ["<b>milk</b>"]
        await page.get_by_role("button", name="Reload the page").click()
        await page.wait_for_function("window.karuPwa?.state.queue !== undefined")
        assert await page.get_by_text("What you saved offline is sent.").is_hidden()
    assert page_errors == []


async def test_a_refused_form_has_its_reason_and_a_way_out(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/login/ada")
        await _order_offline(page, "tea")
        await page.get_by_text("It is sent when").wait_for()
        await page.context.set_offline(False)
        # Also on a page that shows only the other states by itself.
        await page.goto(f"{server.url}/form?own")
        await page.get_by_text("Something you saved offline was not accepted.").wait_for()
        await page.get_by_text("My forms").click()
        listed = page.get_by_role("dialog")
        await listed.get_by_text("There is no tea left.").wait_for()

        # What was just done comes first, or people take the old problem for the answer to it.
        await listed.get_by_role("button", name="Close").click()
        await page.goto(f"{server.url}/form")
        await page.get_by_text("was not accepted").wait_for()
        await _order_offline(page, "milk")
        await page.get_by_text("It is sent when").wait_for()
        assert await page.get_by_label("Item").input_value() == ""
        await page.context.set_offline(False)
        await page.get_by_text("was not accepted").wait_for()
        assert shop.got == ["milk"]
        await page.get_by_role("button", name="Show").click()

        shop.sold_out.clear()
        await listed.get_by_role("button", name="Try again").click()
        await listed.get_by_text("Nothing is waiting.").wait_for()
        assert shop.got == ["milk", "tea"]


async def test_deleting_asks_once_more(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()):
        await _order_offline(page, "milk")
        await page.get_by_role("button", name="Show").click()
        await page.get_by_role("button", name="Delete").click()
        assert await page.evaluate("karuPwa.state.queue.waiting") == 1
        await page.get_by_role("button", name="Delete it for good?").click()
        await page.get_by_text("Nothing is waiting.").wait_for()
        assert await page.evaluate("karuPwa.state.queue.waiting") == 0


async def test_a_closed_notice_stays_closed_until_something_changes(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()):
        notice = page.locator("[data-karu-pwa-notice] .notice")
        await _order_offline(page, "milk")
        await page.get_by_role("button", name="Dismiss").click()
        assert await notice.is_hidden()
        await page.evaluate("dispatchEvent(new Event('online'))")  # still no connection
        await page.evaluate("karuPwa.queued()")
        assert await notice.is_hidden()
        await _order_offline(page, "bread")
        await notice.wait_for()


async def test_a_closed_notice_does_not_hide_a_later_form(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()):
        await _order_offline(page, "milk")
        await page.get_by_role("button", name="Dismiss").click()
        await page.evaluate("karuPwa.queued().then(([{ id }]) => karuPwa.discard(id))")
        await page.context.set_offline(False)
        await page.reload()
        await page.wait_for_function("window.karuPwa?.state.queue !== undefined")
        await page.evaluate("karuPwa.queued()")
        await _order_offline(page, "bread")
        await page.get_by_text("It is sent when").wait_for()


async def test_a_page_with_its_own_messages_shows_no_second_one(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()) as server:
        await page.goto(f"{server.url}/form?own")
        await _order_offline(page, "milk")
        await page.get_by_text("The page says it").wait_for()
        assert await page.locator("[data-karu-pwa-notice] .notice").is_hidden()


async def test_the_next_guest_does_not_see_what_was_typed(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()) as server:
        await _order_offline(page, "tea")
        await page.get_by_text("It is sent when").wait_for()
        await page.context.clear_cookies()
        await page.context.set_offline(False)
        await page.goto(f"{server.url}/form")
        await page.get_by_text("was not accepted").wait_for()
        await page.get_by_role("button", name="Show").click()
        await page.get_by_role("heading", name="New order").wait_for()
        text = await page.get_by_role("dialog").inner_text()
        assert "tea" not in text
        assert "What you typed" not in text
        assert await page.get_by_role("button", name="Delete").is_visible()


async def test_an_expired_session_asks_for_a_new_login(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/login/ada")
        await _order_offline(page, "milk")
        await page.get_by_text("It is sent when").wait_for()
        await page.context.clear_cookies()
        await page.context.set_offline(False)
        await page.get_by_text("Log in again to send it.").wait_for()
        await page.goto(f"{server.url}/login/ada")
        await page.get_by_text("What you saved offline is sent.").wait_for()
        assert shop.got == ["milk"]


async def test_an_app_can_leave_it_out(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop(), PWA(form_notice=False)):
        await _order_offline(page, "milk")
        await page.wait_for_function("karuPwa.state.queue.waiting === 1")
        assert await page.locator("[data-karu-pwa-notice]").count() == 0
