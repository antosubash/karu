"""Forms that are sent with a connection, after the login of their page has ended."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from browser_helpers import until
from test_pwa_notice_e2e import BrowserPage, _Shop, _site
from test_pwa_queue_e2e import _stored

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
async def test_a_form_that_could_wait_stays_filled_in_and_is_not_stored(
    cookies: str, tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, page_errors = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        await page.context.clear_cookies(**({} if cookies == "all" else {"name": cookies}))
        await _order(page, "milk")
        await page.get_by_text(_ENDED).wait_for()
        assert await page.get_by_label("Item").input_value() == "milk"
        assert (await _stored(page), shop.got) == ([], [])
        other = await page.context.new_page()
        await other.goto(f"{server.url}/login/ada")
        async with page.expect_navigation():
            await page.get_by_role("button", name="Try again").click()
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


async def test_an_offline_form_is_not_kept_after_a_logout_in_another_tab(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        other = await page.context.new_page()
        await other.goto(f"{server.url}/logout")
        await _ready(other)
        await other.wait_for_function("!document.cookie.includes('karu-pwa-left')")
        # The session of the guest is over too, so no cookie tells of the logout any more.
        await page.context.clear_cookies()
        await page.context.set_offline(True)
        await _order(page, "milk")
        await page.get_by_role("button", name="Try again").wait_for()
        assert await page.get_by_label("Item").input_value() == "milk"
        assert (await _stored(page), shop.got) == ([], [])

        # The page belongs to its user again once the server has said so.
        shop.busy = True
        await page.context.set_offline(False)
        # Back online, the page also asks who it is, and may get a guest's session just after the
        # login. So log in until the server knows the user.
        who = "karuPwa.ask({type: 'karu:queue', action: 'who'})"
        await until(page, f"fetch('/login/ada').then(() => {who}).then(w => !!w?.owners[0])")
        form = "{url: '/orders', data: {item: 'tea'}}"
        asks = "dispatchEvent(new Event('online'))"
        await until(page, f"({asks}, karuPwa.queue({form})).then(() => true, () => false)")
        assert len(await _stored(page)) == 1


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


async def test_a_page_can_remove_its_button_at_the_submit(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop):
        await _ready(page)
        await page.evaluate("""() => {
          const form = document.querySelector("form[action='/photos']");
          form.addEventListener("submit", ({ submitter }) => submitter.replaceWith("Sending"));
        }""")
        async with page.expect_navigation():
            await _add_photo(page)
        assert shop.got == ["dent photo"]


async def test_what_a_page_disables_once_a_form_is_stored_stays_disabled(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()):
        await _ready(page)
        await page.evaluate("""() => document.addEventListener("karu:queued", (event) => {
          event.preventDefault();
          event.target.querySelector("[type=submit]").disabled = true;
        })""")
        await page.context.set_offline(True)
        await _order(page, "milk")
        await page.get_by_text("It is sent when").wait_for()
        await page.evaluate("karuPwa.queued()")
        assert await page.get_by_role("button", name="Order", exact=True).is_disabled()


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


@pytest.mark.parametrize(
    "change",
    ["button.disabled = true", "fieldset.disabled = true", "form.remove()", "form.reset()"],
)
async def test_what_the_page_does_after_the_submit_changes_nothing(
    change: str, tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/login/ada")
        await _ready(page)
        await page.evaluate(
            """change => {
              const form = document.querySelector("form[action='/photos']");
              const button = form.querySelector("button");
              const fieldset = document.createElement("fieldset");
              fieldset.append(...form.childNodes);
              form.append(fieldset);
              form.elements.note.setAttribute("form", "");
              Object.assign(button, { name: "note", value: "from the button" });
              const after = new Function("form", "button", "fieldset", change);
              form.addEventListener("submit", () => setTimeout(after, 0, form, button, fieldset));
            }""",
            change,
        )
        await page.get_by_label("Photo").set_input_files(_FILE)
        async with page.expect_navigation():
            await page.get_by_role("button", name="Add photo").click()
        assert shop.got == ["from the button photo"]


@pytest.mark.parametrize("query", ["", "?photo"])
async def test_a_form_that_its_page_disables_can_be_sent_again(
    query: str, tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/form{query}")
        await _ready(page)
        await page.evaluate("""() => {
          const form = document.querySelector("form[action='/photos']");
          form.addEventListener("submit", () => setTimeout(() => {
            for (const field of form.elements) field.disabled = true;
          }));
        }""")
        await page.context.set_offline(True)
        await _add_photo(page)
        await page.get_by_text("This form was not sent").wait_for()
        await page.context.set_offline(False)
        async with page.expect_navigation():
            await page.get_by_role("button", name="Try again").click()
        assert shop.got == ["dent photo"]
