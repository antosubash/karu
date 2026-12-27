"""Forms that are sent with a connection, after the login of their page has ended."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from browser_helpers import until
from test_pwa_notice_e2e import BrowserPage, _Shop, _site
from test_pwa_queue_e2e import _stored

from karu.pwa import PWA

pytestmark = pytest.mark.e2e

_ENDED = "You are no longer logged in, so this form was not sent."
_FILE = {"name": "a.txt", "mimeType": "text/plain", "buffer": b"photo"}


async def _ready(page: Any) -> None:
    await page.wait_for_function("window.karuPwa?.state.queue !== undefined")
    await page.evaluate("karuPwa.queued()")


async def _order(page: Any, item: str) -> None:
    await page.get_by_label("Item").fill(item)
    await page.get_by_role("button", name="Order", exact=True).click()


async def _add_photo(page: Any) -> None:
    await page.get_by_label("Note").fill("dent")
    await page.get_by_label("Photo").set_input_files(_FILE)
    await page.get_by_role("button", name="Add photo").click()


@pytest.mark.parametrize("cookies", ["all", "karu_session"])
async def test_a_form_that_can_wait_is_kept_for_the_next_login(
    cookies: str, tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, page_errors = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        await page.context.clear_cookies(**({} if cookies == "all" else {"name": cookies}))
        await _order(page, "milk")
        await page.get_by_text("Saved on this device. Log in again to send it.").wait_for()
        assert page.url == f"{server.url}/form"
        assert shop.got == []
        await page.goto(f"{server.url}/login/ada")
        await page.get_by_text("What you saved offline is sent.").wait_for()
        assert shop.got == ["milk"]
    assert page_errors == []


async def test_another_form_stays_filled_in_and_can_be_sent_after_a_login(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        await page.context.clear_cookies()
        await _add_photo(page)
        await page.get_by_text(_ENDED).wait_for()
        again = page.get_by_role("button", name="Try again")
        await again.click()  # still nobody
        await page.get_by_text(_ENDED).wait_for()
        assert await page.get_by_label("Note").input_value() == "dent"
        assert await page.evaluate("karuPwa.queued()") == []

        async with page.context.expect_page() as opened:
            await page.get_by_role("button", name="Log in").click()
        other = await opened.value
        await other.wait_for_url(f"{server.url}/form")
        await other.goto(f"{server.url}/login/ada")
        async with page.expect_navigation():
            await again.click()
        assert shop.got == ["dent photo"]


async def test_nothing_is_kept_after_a_logout_in_another_tab(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        other = await page.context.new_page()
        for path in ("/logout", "/login/bob"):
            await other.goto(server.url + path)
            await _order(page, "milk")
            await page.get_by_text(_ENDED).wait_for()
            assert await page.get_by_label("Item").input_value() == "milk"
            assert await other.evaluate("karuPwa.queued()") == []
        await other.goto(f"{server.url}/login/ada")
        async with page.expect_navigation():
            await page.get_by_role("button", name="Try again").click()
        assert shop.got == ["milk"]


async def test_nothing_is_kept_when_the_session_after_a_logout_is_gone_too(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        other = await page.context.new_page()
        await other.goto(f"{server.url}/logout")
        await _ready(other)
        await until(other, "Promise.resolve(!document.cookie.includes('karu-pwa-left'))")
        await page.context.clear_cookies()
        await _order(page, "milk")
        await page.get_by_text(_ENDED).wait_for()
        assert await _stored(page) == []


async def test_nothing_is_kept_after_a_logout_while_the_server_is_asked(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        await page.evaluate("""() => {
          const { ask } = karuPwa;
          karuPwa.ask = async function (message) {
            if (message.action === "who") await fetch("/logout");
            return ask.call(this, message);
          };
        }""")
        await _order(page, "milk")
        await page.get_by_text(_ENDED).wait_for()
        assert await _stored(page) == []


async def test_a_new_login_is_not_taken_for_the_logout_before_it(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()) as server:
        for path in ("/login/ada", "/logout"):  # no page with the scripts opens after these
            assert (await page.context.request.get(server.url + path)).ok
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        await page.context.set_offline(True)
        await _order(page, "milk")
        await page.get_by_text("It is sent when you are online again.").wait_for()


async def test_without_the_notice_a_form_is_kept_too(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop, PWA(form_notice=False)) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        await page.context.clear_cookies()
        await _order(page, "milk")
        await page.wait_for_function("karuPwa.state.queue.expired")
        assert (len(await _stored(page)), shop.got) == (1, [])


async def test_a_form_without_a_token_needs_no_login(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        await page.evaluate("document.querySelector('[action=\"/photos\"] [name=_token]').remove()")
        await page.context.clear_cookies()
        async with page.expect_navigation():
            await _add_photo(page)


async def test_a_guests_form_is_sent_with_the_token_of_the_new_session(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop):
        await _ready(page)
        await page.context.clear_cookies()
        async with page.expect_navigation():
            await _add_photo(page)
        assert shop.got == ["dent photo"]


async def test_a_button_without_a_form_to_fill_in_says_that_nothing_was_done(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop):
        clear = page.get_by_role("button", name="Clear")
        await page.context.set_offline(True)
        await clear.click()
        await page.get_by_text("There is no connection, so nothing was done.").wait_for()
        await page.context.set_offline(False)
        async with page.expect_navigation():
            await clear.click()
        assert shop.got == ["cleared"]
        await _ready(page)
    # The browser still has a network, and only the server is away.
    await clear.click()
    await page.get_by_text("There is no connection, so nothing was done.").wait_for()


async def test_a_button_that_is_disabled_by_its_page_is_still_sent(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop):
        await _ready(page)
        await page.evaluate("""() => {
          const form = document.querySelector("form[action='/photos']");
          form.elements.note.remove();
          const button = form.querySelector("button");
          Object.assign(button, { name: "note", value: "from the button" });
          form.addEventListener("submit", () => setTimeout(() => (button.disabled = true)));
        }""")
        await page.get_by_label("Photo").set_input_files(_FILE)
        async with page.expect_navigation():
            await page.get_by_role("button", name="Add photo").click()
        assert shop.got == ["from the button photo"]
