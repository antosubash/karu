"""A logout deletes the forms of the user, so the page asks before it."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from test_pwa_expired_e2e import _order, _ready
from test_pwa_notice_e2e import BrowserPage, _Shop, _site
from test_pwa_queue_e2e import _stored

from karu.testing import LiveServer

pytestmark = pytest.mark.e2e

_PACKAGES = Path(__file__).parents[2] / "packages"


async def _with_a_waiting_form(page: Any, server: LiveServer, shop: _Shop, item: str) -> None:
    """Keep a form that the server is too busy for, and press "Leave"."""
    await page.goto(f"{server.url}/login/ada")
    await _ready(page)
    shop.busy = True
    await page.context.set_offline(True)
    await _order(page, item)
    await page.get_by_text("It is sent when").wait_for()
    await page.context.set_offline(False)
    await page.get_by_role("button", name="Leave").click()
    await page.get_by_text("Logging out deletes it.").wait_for()


async def test_a_logout_goes_on_when_nothing_waits(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        await page.get_by_role("button", name="Leave").click()
        await page.wait_for_url(f"{server.url}/form?left")


async def test_waiting_forms_can_be_sent_before_the_logout(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await _with_a_waiting_form(page, server, shop, "milk")
        shop.busy = False
        await page.get_by_role("button", name="Send now").click()
        await page.wait_for_url(f"{server.url}/form?left")
        assert shop.got == ["milk"]


async def test_waiting_forms_can_be_deleted_or_the_logout_cancelled(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await _with_a_waiting_form(page, server, shop, "milk")
        await page.get_by_role("button", name="Cancel").click()
        assert await page.get_by_role("dialog", name="Log out?").is_hidden()
        assert len(await _stored(page)) == 1
        await page.get_by_role("button", name="Leave").click()
        await page.get_by_role("button", name="Log out and delete").click()
        await page.wait_for_url(f"{server.url}/form?left")
        await page.wait_for_function("!document.cookie.includes('karu-pwa-left')")
        assert (await _stored(page), shop.got) == ([], [])


async def test_a_refused_form_holds_up_the_logout_too(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await _with_a_waiting_form(page, server, shop, "tea")
        shop.busy = False
        question = page.get_by_role("dialog", name="Log out?")
        await question.get_by_role("button", name="Send now").click()
        await page.get_by_text("Not everything could be sent.").wait_for()
        assert await question.get_by_role("button", name="Send now").is_hidden()
        assert await page.evaluate(
            "document.activeElement.shadowRoot.activeElement.textContent"
        ) == ("Show")
        await question.get_by_role("button", name="Show").click()
        listed = page.get_by_role("dialog", name="Saved on this device")
        await listed.get_by_text("There is no tea left.").wait_for()
        assert page.url == f"{server.url}/form"


async def test_a_cancelled_logout_can_be_tried_again(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    # A usual guard against a second click.
    await page.add_init_script(
        "addEventListener('submit', ({ submitter }) => "
        "setTimeout(() => { if (submitter) submitter.disabled = true; }), true);"
    )
    async with _site(tmp_path, page, shop) as server:
        await _with_a_waiting_form(page, server, shop, "milk")
        for _ in range(2):
            await page.get_by_role("button", name="Cancel").click()
            await page.get_by_role("button", name="Leave", disabled=False).click()
            await page.get_by_text("Logging out deletes it.").wait_for()


def test_the_logout_forms_of_karu_ask() -> None:
    forms = [
        tag
        for view in _PACKAGES.glob("*/src/**/*.html")
        for tag in re.findall(r"<form\b(?:{{.*?}}|[^>])*>", view.read_text(encoding="utf-8"))
        if "logout" in tag.replace("data-pwa-logout", "").replace("logout-form", "")
    ]
    assert len(forms) >= 7
    assert [tag for tag in forms if "data-pwa-logout" not in tag] == []
