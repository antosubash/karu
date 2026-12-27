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
from karu.web import Request, Response, back, json_response, redirect

pytestmark = pytest.mark.e2e

type BrowserPage = tuple[Any, list[str], list[str]]

_FORM = """<!doctype html><html lang="en"><head><title>Order</title>
<link rel="stylesheet" href="{{ theme_stylesheet() }}">
{{ pwa_head() }}</head><body>
<p>{{ flash("saved", "") }}</p>
<form method="post" action="/orders" data-pwa-queue="New order">{{ csrf_field() }}
<input type="hidden" name="version" value="7">
<label>Item <input name="item" required></label>
<label><input type="checkbox" name="gift" value="yes"> As a gift</label>
<fieldset><legend>Size</legend>
<label><input type="radio" name="size" value="s"> Small</label>
<label><input type="radio" name="size" value="l"> Large</label></fieldset>
<label>Delivery <select name="how"><option value="1">Pick up</option>
<option value="2">By post</option></select></label>
<fieldset disabled><label>Not sent <input name="off" value="x"></label></fieldset>
<input type="submit" value="Order"></form>
<form method="post" action="/photos" enctype="multipart/form-data"{{ " data-pwa-queue" if photo }}>
{{ csrf_field() }}<input name="note" aria-label="Note">
<input type="file" name="photo" aria-label="Photo">
<button>Add photo</button></form>
<form method="post" action="/clear">{{ csrf_field() }}<button>Clear</button></form>
<form method="post" action="/leave" data-pwa-logout>{{ csrf_field() }}<button>Leave</button></form>
{% if lines %}<form method="post" action="/orders" data-pwa-queue="New line">
<input name="item" aria-label="New line"></form>
{% for line in lines %}<form method="post" action="/orders" data-pwa-queue="Line">
<input type="hidden" name="version" value="{{ line }}"><input name="item" aria-label="{{ line }}">
<button>Save {{ line }}</button></form>{% endfor %}{% endif %}
{% if own %}<div data-pwa-queue-status="waiting" hidden>The page says it</div>
<a data-pwa-queue-open hidden>My forms</a>{% endif %}</body></html>"""

# That of Karu's own packages. Playwright itself needs the "eval".
_CSP = "default-src 'self'; style-src 'self'; script-src 'self' 'unsafe-eval'"


class _Shop:
    def __init__(self) -> None:
        self.got: list[str] = []
        self.versions: list[str] = []
        self.sold_out = {"tea"}
        self.for_users = False
        self.lines = ["one", "two"]
        self.busy = False
        self.delivers = True
        self.goes_back = False

    async def show(self, request: Request) -> Response:
        if self.for_users and request.session.user_id is None:
            return view("login")
        lines = self.lines if "lines" in request.query_params else []
        asked = request.query_params
        given = {"own": "own" in asked, "lines": lines, "photo": "photo" in asked}
        page = view("form", given)
        return page.with_header("Content-Security-Policy", _CSP)

    async def photo(self, request: Request) -> Response:
        data = await request.form()
        photo: Any = data["photo"]
        self.got.append(f"{data['note']} {(await photo.read()).decode()}")
        return redirect("/form")

    async def clear(self, _request: Request) -> Response:
        self.got.append("cleared")
        return redirect("/form")

    async def leave(self, request: Request) -> Response:
        await request.app.session_guard.logout(request)
        return redirect("/form?left")

    async def store(self, request: Request) -> Response:
        if self.busy:  # a form that waits goes on waiting
            return json_response({"message": "Busy"}, status=503)
        item = str((await request.form())["item"])
        if item in self.sold_out:
            raise ValidationError({"item": [f"There is no {item} left."]})
        if not self.delivers:
            raise ValidationError({"how": ["Nobody can bring it."]})
        self.got.append(item)
        self.versions.append(str((await request.form())["version"]))
        request.session.flash("saved", f"Ordered {item}.")
        return back(request) if self.goes_back else redirect("/form")


@contextlib.asynccontextmanager
async def _site(
    tmp_path: Path, page: Any, shop: _Shop, pwa: PWA | None = None
) -> AsyncGenerator[LiveServer]:
    (tmp_path / "form.html").write_text(_FORM, encoding="utf-8")
    login = "<html><head>{{ pwa_head() }}</head><body>Please log in</body></html>"
    (tmp_path / "login.html").write_text(login, encoding="utf-8")

    async def raw(_request: Request) -> Response:
        return redirect("/form")

    async def strict(_request: Request) -> Response:
        raise ValidationError({"a": ["Not this one."]})

    def add(group: Router) -> None:
        group.get("/form", shop.show)
        group.post("/orders", shop.store)
        group.post("/raw", raw)
        group.post("/strict", strict)
        group.post("/photos", shop.photo)
        group.post("/clear", shop.clear)
        group.post("/leave", shop.leave)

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
        # The browser sets it before it paints the notice, but a test can look in between.
        await page.wait_for_function(
            "getComputedStyle(document.documentElement)"
            ".getPropertyValue('--karu-pwa-notice').endsWith('px')"
        )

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


async def test_a_form_for_something_that_is_gone_offers_no_correction(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()):
        await page.evaluate("document.querySelector('form').action = '/orders/7'")  # no route
        await _refused(page, "tea")
        await page.get_by_role("button", name="Show").click()
        listed = page.get_by_role("dialog", name="Saved on this device")
        await listed.get_by_text("What you typed").wait_for()
        assert await listed.get_by_role("button", name="Delete").is_visible()
        assert await listed.get_by_role("button", name="Correct").count() == 0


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


async def _refused(page: Any, item: str) -> None:
    await _order_offline(page, item)
    await page.get_by_text("It is sent when").wait_for()
    await page.context.set_offline(False)
    await page.get_by_text("was not accepted").wait_for()


async def _correct(page: Any) -> None:
    await page.get_by_role("button", name="Show").click()
    await page.get_by_role("button", name="Correct").click()
    await page.get_by_text("Correct it and send it again.").wait_for()


async def test_a_refused_form_opens_filled_in_and_is_sent_once(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.get_by_label("As a gift").check()
        await _refused(page, "tea")
        await page.goto(f"{server.url}/form?own")  # it was on another page
        await _correct(page)
        assert page.url == f"{server.url}/form"
        item = page.get_by_label("Item")
        assert await item.input_value() == "tea"
        assert await item.get_attribute("aria-invalid") == "true"
        assert await page.get_by_label("Large").is_checked()
        assert await page.get_by_label("As a gift").is_checked()
        await page.get_by_text("There is no tea left.").wait_for()

        # Refused again, it is still one form, and still filled in.
        await item.fill("coffee")
        shop.sold_out.add("coffee")
        await page.get_by_role("button", name="Order", exact=True).click()
        await page.get_by_text("There is no coffee left.").wait_for()
        assert len(await page.evaluate("karuPwa.queued()")) == 1
        assert await item.input_value() == "coffee"

        # With a connection it ends like any other form: on the next page, with its message.
        await item.fill("milk")
        async with page.expect_navigation():
            await page.get_by_role("button", name="Order", exact=True).click()
        await page.get_by_text("Ordered milk.").wait_for()
        assert shop.got == ["milk"]
        await page.wait_for_function("window.karuPwa?.queued !== undefined")
        assert await page.evaluate("karuPwa.queued()") == []


async def test_a_second_refusal_marks_only_what_is_wrong_now(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop):
        await _refused(page, "tea")
        await _correct(page)
        await page.get_by_label("Item").fill("milk")
        shop.delivers = False
        await page.get_by_role("button", name="Order", exact=True).click()
        await page.get_by_text("Nobody can bring it.").wait_for()
        invalid = "Array.from(document.querySelectorAll('[aria-invalid]'), (e) => e.name)"
        assert await page.evaluate(invalid) == ["how"]
        assert await page.evaluate("document.activeElement.name") == "how"


async def test_a_correction_can_go_back_to_its_page(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    shop.goes_back = True
    async with _site(tmp_path, page, shop) as server:
        await _refused(page, "tea")
        await _correct(page)
        await page.get_by_label("Item").fill("milk")
        await page.get_by_role("button", name="Order", exact=True).click()
        await page.get_by_text("Ordered milk.").wait_for()
        assert page.url == f"{server.url}/form"


async def test_a_correction_without_an_answer_waits_as_any_form(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop):
        await _refused(page, "tea")
        await _correct(page)
        await page.get_by_label("Item").fill("milk")
        shop.busy = True
        await page.get_by_role("button", name="Order", exact=True).click()
        await page.get_by_text("It is sent when").wait_for()
        await page.wait_for_function("document.querySelector('[name=item]').value === ''")
        shop.busy = False
        await page.evaluate("dispatchEvent(new Event('online'))")
        await page.get_by_text("What you saved offline is sent.").wait_for()
        await page.reload()
        assert await page.get_by_text("Ordered milk.").count() == 0
        assert shop.got == ["milk"]


async def test_giving_up_a_correction_loses_nothing(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()) as server:
        await _refused(page, "tea")
        await _correct(page)
        await page.get_by_label("Item").fill("something else")
        await page.goto(f"{server.url}/form")
        await page.get_by_text("was not accepted.").wait_for()
        [form] = await page.evaluate("karuPwa.queued()")
        assert form["data"]["item"] == "tea"
        assert await page.get_by_label("Item").input_value() == ""


async def test_a_correction_goes_into_the_form_it_came_from(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/form?lines")
        await page.context.set_offline(True)
        await page.get_by_label("two").fill("tea")
        await page.get_by_role("button", name="Save two").click()
        await page.get_by_text("It is sent when").wait_for()
        await page.context.set_offline(False)
        await page.get_by_text("was not accepted").wait_for()
        await _correct(page)
        assert await page.get_by_label("one").input_value() == ""
        await page.get_by_label("two").fill("milk")
        async with page.expect_navigation():
            await page.get_by_role("button", name="Save two").click()
        assert (shop.got, shop.versions) == (["milk"], ["two"])


async def test_a_correction_survives_a_login(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/login/ada")
        await _refused(page, "tea")
        shop.for_users = True
        await page.get_by_role("button", name="Show").click()
        await page.context.clear_cookies()
        await page.evaluate("document.querySelector('form').remove()")
        await page.get_by_role("button", name="Correct").click()
        await page.get_by_text("Please log in").wait_for()
        await page.goto(f"{server.url}/login/ada")
        await page.get_by_text("Correct it and send it again.").wait_for()
        assert await page.get_by_label("Item").input_value() == "tea"


async def test_a_script_corrects_a_form_of_its_own(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()) as server:
        await page.evaluate(
            "karuPwa.queue({url: '/strict', data: {a: [1]}, label: 'Mine', page: '/form?own'})"
        )
        await page.get_by_text("was not accepted").wait_for()
        await page.get_by_role("button", name="Show").click()
        await page.get_by_role("button", name="Correct").click()
        await page.wait_for_url(f"{server.url}/form?own")
        await page.wait_for_function("window.karuPwa?.toCorrect !== undefined")
        refused = await page.evaluate("karuPwa.toCorrect()")
        assert refused["data"] == {"a": [1]}
        # Inertia says this for the first page too.
        await page.evaluate("document.dispatchEvent(new Event('inertia:navigate'))")
        assert await page.evaluate("karuPwa.toCorrect()") == refused  # React asks twice
        correction = {"url": "/raw", "data": {"a": [2]}, "corrects": refused["id"]}
        await page.evaluate("form => karuPwa.queue(form)", correction)
        await page.wait_for_function("karuPwa.state.queue.sent")
        assert await page.evaluate("karuPwa.toCorrect()") is None  # it is done
        name = "form => karuPwa.queue(form).catch(error => error.name)"
        assert await page.evaluate(name, correction) == "SettledError"
        assert await page.evaluate("karuPwa.queued()") == []
        wrong = "karuPwa.queue({url: '/x', page: 'https://example.com/'}).catch(e => e.message)"
        assert "of this site" in await page.evaluate(wrong)


async def test_another_guest_gets_no_correction(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()) as server:
        await _refused(page, "tea")
        await page.goto(f"{server.url}/form?own")
        await page.get_by_role("button", name="Show").click()
        await page.context.set_offline(True)
        await page.get_by_role("button", name="Correct").click()
        await page.get_by_role("heading", name="You are offline").wait_for()
        await page.context.clear_cookies()
        await page.context.set_offline(False)  # the page opens by itself
        await page.get_by_text("was not accepted.").wait_for()
        assert await page.evaluate("karuPwa.toCorrect()") is None
        assert await page.get_by_label("Item").input_value() == ""


async def test_a_correction_never_goes_into_the_form_of_something_else(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/form?lines")
        await page.context.set_offline(True)
        await page.get_by_label("two").fill("tea")
        await page.get_by_role("button", name="Save two").click()
        await page.get_by_text("It is sent when").wait_for()
        shop.lines = ["one"]
        await page.context.set_offline(False)
        await page.goto(f"{server.url}/form?own")
        await page.get_by_role("button", name="Show").click()
        await page.get_by_role("button", name="Correct").click()
        await page.get_by_text("This form is not on its page any more.").wait_for()
        assert await page.get_by_label("one").input_value() == ""
        assert await page.get_by_label("New line").input_value() == ""
        assert len(await page.evaluate("karuPwa.queued()")) == 1


async def test_another_form_can_be_kept_during_a_correction(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/form?lines")
        await page.context.set_offline(True)
        await page.get_by_label("Item").fill("tea")
        await page.get_by_role("button", name="Order", exact=True).click()
        await page.get_by_text("It is sent when").wait_for()
        await page.context.set_offline(False)
        await _correct(page)
        why = page.get_by_text("There is no tea left.").first  # the list has it too
        await why.wait_for()
        await page.context.set_offline(True)
        await page.get_by_label("two").fill("bread")
        await page.get_by_role("button", name="Save two").click()
        await page.get_by_text("It is sent when").wait_for()
        await page.context.set_offline(False)
        await why.wait_for()
        assert shop.got == ["bread"]


async def test_a_correction_that_cannot_be_kept_says_so(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()):
        await _refused(page, "tea")
        await _correct(page)
        await page.get_by_label("Item").fill("x" * 1_000_001)
        await page.get_by_role("button", name="Order", exact=True).click()
        await page.get_by_text("This form was not sent, and is still filled in.").wait_for()


async def test_a_correction_of_something_sent_meanwhile_asks_first(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop):
        await _refused(page, "tea")
        await _correct(page)
        shop.sold_out.clear()
        await page.evaluate("karuPwa.queued().then(([{ id }]) => karuPwa.retry(id))")
        await page.wait_for_function("karuPwa.state.queue.sent")
        await page.get_by_label("Item").fill("milk")
        await page.get_by_role("button", name="Order", exact=True).click()
        await page.get_by_text("What this corrects has been sent or deleted.").wait_for()
        assert await page.get_by_label("Item").input_value() == "milk"
        assert shop.got == ["tea"]
        await _order_offline(page, "milk")
        await page.get_by_text("It is sent when").wait_for()
        await page.context.set_offline(False)
        await page.get_by_text("What you saved offline is sent.").wait_for()
        assert shop.got == ["tea", "milk"]


async def test_filling_in_a_form_does_not_send_it(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop):
        await _refused(page, "tea")
        shop.sold_out.clear()
        await page.evaluate("""() => document.querySelector("form").addEventListener(
          "change", ({ currentTarget }) => currentTarget.requestSubmit())""")
        await _correct(page)
        assert await page.get_by_label("Large").is_checked()
        await page.evaluate("karuPwa.queued()")
        assert shop.got == []
        assert await page.evaluate("karuPwa.state.queue.refused") == 1


@pytest.mark.parametrize("query", ["", "?photo"])
async def test_a_form_with_a_photo_stays_and_can_be_sent_again(
    query: str, tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/form{query}")
        await page.evaluate("navigator.serviceWorker.ready")
        await page.context.set_offline(True)
        await page.get_by_label("Note").fill("dent")
        file = {"name": "a.txt", "mimeType": "text/plain", "buffer": b"photo"}
        await page.get_by_label("Photo").set_input_files(file)
        await page.get_by_role("button", name="Add photo").click()
        await page.get_by_text("This form was not sent").wait_for()
        assert await page.evaluate("karuPwa.queued()") == []
        again = page.get_by_role("button", name="Try again")
        await again.click()  # still no connection
        await page.get_by_text("This form was not sent").wait_for()
        await page.context.set_offline(False)
        async with page.expect_navigation():
            await again.click()
        assert shop.got == ["dent photo"]


async def test_a_photo_can_be_sent_when_only_the_check_fails(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    shop = _Shop()
    async with _site(tmp_path, page, shop) as server:
        await page.goto(f"{server.url}/form?photo")
        await page.evaluate("navigator.serviceWorker.ready")
        # As behind some proxies.
        await page.evaluate("karuPwa.connected = karuPwa.ask = async () => null")
        file = {"name": "a.txt", "mimeType": "text/plain", "buffer": b"photo"}
        await page.get_by_label("Photo").set_input_files(file)
        await page.get_by_role("button", name="Add photo").click()
        async with page.expect_navigation():
            await page.get_by_role("button", name="Try again").click()
        assert shop.got == ["None photo"]


async def test_a_form_that_is_held_during_a_correction_says_so(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop()):
        await _refused(page, "tea")
        await _correct(page)
        await page.context.set_offline(True)
        await page.get_by_role("button", name="Add photo").click()
        await page.get_by_text("This form was not sent, and is still filled in.").wait_for()
        assert await page.get_by_role("button", name="Try again").is_visible()


async def test_without_a_notice_the_browser_shows_its_own_error(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Shop(), PWA(form_notice=False)):
        await page.context.set_offline(True)
        async with page.expect_event("requestfailed"):
            await page.get_by_role("button", name="Add photo").click()
