"""Forms that wait for a connection, in a real browser with a real server."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from browser_helpers import until
from pwa_helpers import LoginRoutes, People

from karu import Options, Routes
from karu._internal.errors import ValidationError
from karu.pwa import PWA
from karu.routing import Router
from karu.testing import LiveServer, live_server
from karu.view import view
from karu.web import Request, Response, json_response, redirect

pytestmark = pytest.mark.e2e

type BrowserPage = tuple[Any, list[str], list[str]]

_FORM = """<!doctype html><html lang="en"><head><title>Order</title>{{ pwa_head() }}</head><body>
<p data-saved>{{ flash("saved", "") }}</p>
<form method="post" action="/orders" data-pwa-queue="New order"{{ " data-pwa-keep" if keep }}>
{% if not shared %}{{ csrf_field() }}{% endif %}
<input name="item" aria-label="Item" value="{{ item }}" required>
{% if secret %}<input name="pin" type="password" aria-label="PIN">{% endif %}
<button name="kind" value="plain">Order</button>
<button name="kind" value="fast">Order fast</button></form>
<p data-pwa-queue-status="waiting" hidden>Waiting for a connection</p>
<p data-pwa-queue-status="sent" hidden>Sent</p>
<p data-pwa-queue-status="refused" hidden>Not accepted</p>
<p data-pwa-queue-status="failed" hidden>Not kept</p></body></html>"""


@dataclass
class _Orders:
    """What reached the handler: who sent what."""

    got: list[tuple[str, str, str]] = field(default_factory=list)
    lose_answers: int = 0
    busy: bool = False
    broken: str = ""

    async def store(self, request: Request) -> Response:
        data = await request.form()
        item = str(data["item"])
        assert not request.expects_json() or "_token" not in data
        if item == self.broken:
            raise RuntimeError("The app fails with this one.")
        if item == "bad":
            raise ValidationError({"item": ["We don't have it."]})
        session = request.session
        self.got.append((str(session.user_id or ""), item, str(data["kind"])))
        session.flash("saved", f"Saved {item}")
        return redirect("/form")

    async def lose(self, request: Request, next: Any) -> Response:
        """Do the work, and then answer as a proxy does that lost the server's own answer.

        When ``busy``, don't do it.
        """
        if self.busy and request.headers.get("x-karu-submission"):
            return json_response({"message": "Busy"}, status=503)
        response = await next(request)
        if self.lose_answers and request.headers.get("x-karu-submission"):
            self.lose_answers -= 1
            return json_response({"message": "Bad gateway"}, status=502)
        return response


def _options(tmp_path: Path, orders: _Orders) -> Options:
    (tmp_path / "form.html").write_text(_FORM, encoding="utf-8")

    async def show(request: Request) -> Response:
        asked = request.query_params
        given = {
            "secret": "secret" in asked,
            "keep": "keep" in asked,
            "item": asked.get("item", ""),
            "shared": request.is_shareable,
        }
        return view("form", given)

    async def raw(request: Request) -> Response:
        return json_response({"data": await request.json(), "user": request.session.user_id})

    def add(group: Router) -> None:
        group.get("/form", show)
        group.post("/orders", orders.store)
        group.put("/raw", raw)

    def web(router: Router) -> None:
        LoginRoutes(add)(router)
        router.get("/shared", show).shareable()

    return Options(
        pwa=PWA(),
        users=People(),
        views_path=str(tmp_path),
        routes=Routes(web=web),
        middleware=lambda stacks: stacks.global_.append(orders.lose),
    )


@contextlib.asynccontextmanager
async def _site(tmp_path: Path, page: Any, orders: _Orders) -> AsyncGenerator[LiveServer]:
    async with live_server(_options(tmp_path, orders)) as server:
        await page.goto(f"{server.url}/form")
        await page.wait_for_function("navigator.serviceWorker.controller !== null")
        yield server


async def _order(page: Any, item: str, button: str = "Order") -> None:
    await page.get_by_label("Item").fill(item)
    await page.get_by_role("button", name=button, exact=True).click()


async def _order_offline(page: Any, item: str, button: str = "Order") -> None:
    await page.context.set_offline(True)
    await _order(page, item, button)
    await page.get_by_text("Waiting for a connection").wait_for()


async def _stored(page: Any) -> list[dict[str, Any]]:
    """Everything in the browser's database, whoever it belongs to."""
    return await page.evaluate("""() => new Promise((resolve, reject) => {
      const open = indexedDB.open("karu-pwa");
      open.onerror = () => reject(open.error);
      open.onsuccess = () => {
        const all = open.result.transaction("forms").objectStore("forms").getAll();
        all.onsuccess = () => { open.result.close(); resolve(all.result); };
      };
    })""")


async def _worker_is_idle(page: Any) -> None:
    """Wait until the worker has looked at the forms, by taking the lock that it holds."""
    await page.wait_for_function("window.karuPwa?.state.queue !== undefined")
    await page.evaluate("karuPwa.queued()")
    await asyncio.sleep(0.3)
    await page.evaluate("navigator.locks.request('karu-pwa-queue', () => {})")


async def test_an_online_form_is_the_browsers_own_submit(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, console_errors, page_errors = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders):
        await page.evaluate("""() => {
          window.asked = 0;
          document.querySelector("form").addEventListener("submit", () => {
            sessionStorage.asked = Number(sessionStorage.asked || 0) + 1;
          });
        }""")
        await _order(page, "tea", "Order fast")
        await page.get_by_text("Saved tea").wait_for()  # the redirect and its message
        assert orders.got == [("", "tea", "fast")]
        assert await page.evaluate("sessionStorage.asked") == "1"
        assert await _stored(page) == []
        assert await page.locator("[data-pwa-queue-status]:visible").count() == 0
    assert console_errors == page_errors == []


async def test_an_offline_form_is_sent_when_the_connection_is_back(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, page_errors = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders) as server:
        await page.goto(f"{server.url}/login/ada")
        await _worker_is_idle(page)
        await _order_offline(page, "tea\u00e9 & milk", "Order fast")
        assert await page.get_by_label("Item").input_value() == ""
        [form] = await page.evaluate("karuPwa.queued()")
        assert form["data"] == {"item": "tea\u00e9 & milk", "kind": "fast"}
        assert (form["label"], form["state"]) == ("New order", "waiting")
        [stored] = await _stored(page)
        assert "_token" not in stored["body"]
        assert orders.got == []

        await page.context.set_offline(False)
        await page.get_by_text("Sent", exact=True).wait_for()
        assert orders.got == [("ada", "tea\u00e9 & milk", "fast")]
        assert await _stored(page) == []
        await page.reload()
        assert await page.locator("[data-saved]").inner_text() == ""  # nor its message
        await _worker_is_idle(page)
        assert len(orders.got) == 1
    assert page_errors == []


async def test_a_server_that_is_down_counts_as_no_connection(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders) as server:
        port = server.port
        await _worker_is_idle(page)
    await _order(page, "tea")
    await page.get_by_text("Waiting for a connection").wait_for()
    async with live_server(_options(tmp_path, orders), port=port):
        await page.goto(f"{server.url}/form")  # opening the app is enough
        await page.wait_for_function("karuPwa.state.queue.waiting === 0")
        await _worker_is_idle(page)
        assert orders.got == [("", "tea", "plain")]


async def test_a_logout_deletes_the_forms(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders) as server:
        await page.goto(f"{server.url}/login/ada")
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        # In another tab. The page itself is still offline and doesn't hear of it.
        assert (await page.context.request.get(f"{server.url}/logout")).ok
        assert len(await _stored(page)) == 1
        other = await page.context.new_page()
        await page.close()
        await other.context.set_offline(False)
        await other.goto(f"{server.url}/form")
        await _worker_is_idle(other)
        assert await _stored(other) == []
        assert "karu-pwa-left" not in await other.evaluate("document.cookie")
        await other.goto(f"{server.url}/login/ada")
        await _worker_is_idle(other)
        assert orders.got == []


async def test_another_user_never_sends_it_and_an_expired_session_keeps_it(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders) as server:
        await page.goto(f"{server.url}/login/ada")
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        blank = await page.context.new_page()
        await page.close()
        # Nobody logs out. The session just ends, and then somebody else signs in.
        await page.context.clear_cookies()
        await page.context.set_offline(False)
        for path in ("/form", "/login/bob"):
            await blank.goto(server.url + path)
            await _worker_is_idle(blank)
            assert orders.got == []
            assert await blank.evaluate("karuPwa.queued()") == []  # it is not theirs to see
            assert await blank.get_by_text("Waiting for a connection").is_hidden()
            assert len(await _stored(blank)) == 1
        await blank.goto(f"{server.url}/logout")  # bob's logout is not ada's
        await _worker_is_idle(blank)
        assert len(await _stored(blank)) == 1
        await blank.goto(f"{server.url}/login/ada")
        await _worker_is_idle(blank)
        assert orders.got == [("ada", "tea", "plain")]
        assert await _stored(blank) == []


async def test_the_background_sync_asks_who_is_signed_in(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders) as server:
        await page.goto(f"{server.url}/login/ada")
        await _worker_is_idle(page)
        devtools = await page.context.new_cdp_session(page)
        found: asyncio.Future[str] = asyncio.get_running_loop().create_future()

        def registered(event: Any) -> None:
            if event["registrations"] and not found.done():
                found.set_result(event["registrations"][0]["registrationId"])

        devtools.on("ServiceWorker.workerRegistrationUpdated", registered)
        await devtools.send("ServiceWorker.enable")
        sync = {
            "origin": server.url,
            "registrationId": await asyncio.wait_for(found, 10),
            "tag": "karu-pwa-queue",
            "lastChance": False,
        }
        await _order_offline(page, "tea")
        # Without the page's own reaction to the connection, only the sync event is left.
        await page.evaluate("addEventListener('online', e => e.stopImmediatePropagation(), true)")
        await page.evaluate(
            "document.addEventListener('visibilitychange', e => e.stopImmediatePropagation(), true)"
        )
        cookies = await page.context.cookies()
        await page.context.clear_cookies()
        await page.context.set_offline(False)
        await page.evaluate("fetch('/login/bob')")
        await devtools.send("ServiceWorker.dispatchSyncEvent", sync)
        await _worker_is_idle(page)
        assert orders.got == []
        assert len(await _stored(page)) == 1

        await page.context.clear_cookies()
        await page.context.add_cookies(cookies)
        await devtools.send("ServiceWorker.dispatchSyncEvent", sync)
        await _worker_is_idle(page)
        assert orders.got == [("ada", "tea", "plain")]


async def test_a_refused_form_stays_until_the_person_decides(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders):
        await _worker_is_idle(page)
        await _order_offline(page, "bad")
        await page.context.set_offline(False)
        await page.get_by_text("Not accepted", exact=True).first.wait_for()
        [form] = await page.evaluate("karuPwa.queued()")
        assert (form["state"], form["status"]) == ("refused", 422)
        assert form["errors"] == {"item": ["We don't have it."]}
        assert form["message"]
        await page.reload()
        await _worker_is_idle(page)
        assert await page.evaluate("karuPwa.state.queue.refused") == 1  # not sent by itself
        await page.evaluate("id => karuPwa.retry(id)", form["id"])
        await page.wait_for_function("karuPwa.state.queue.refused === 1")
        await _worker_is_idle(page)
        await page.evaluate("id => karuPwa.discard(id)", form["id"])
        await page.wait_for_function("karuPwa.state.queue.refused === 0")
        assert await _stored(page) == []
        assert orders.got == []


async def test_a_lost_answer_does_not_repeat_the_work(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders(lose_answers=1)
    async with _site(tmp_path, page, orders) as server:
        await page.goto(f"{server.url}/login/ada")
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        await page.context.set_offline(False)
        await page.wait_for_function("karuPwa.state.online")
        await _worker_is_idle(page)
        assert len(orders.got) == 1
        await page.reload()
        await page.wait_for_function("karuPwa.state.queue.waiting === 0")
        await _worker_is_idle(page)
        assert await _stored(page) == []
        assert len(orders.got) == 1


async def test_two_tabs_send_a_form_once(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders) as server:
        await _worker_is_idle(page)
        tabs = [await page.context.new_page() for _ in range(3)]
        for tab in tabs:
            await tab.goto(f"{server.url}/form")
        await _order_offline(page, "tea")
        await page.context.set_offline(False)  # which every tab notices
        await page.wait_for_function("karuPwa.state.queue.waiting === 0")
        await _worker_is_idle(page)
        assert orders.got == [("", "tea", "plain")]


async def test_a_form_with_a_password_is_never_kept(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Orders()) as server:
        await page.goto(f"{server.url}/form?secret=1")
        await _worker_is_idle(page)
        await page.context.set_offline(True)
        await _order(page, "tea")
        await page.get_by_text("Not kept").wait_for()
        assert await page.get_by_label("Item").input_value() == "tea"
        await page.context.set_offline(False)
        await page.goto(f"{server.url}/form")
        assert await _stored(page) == []


async def test_a_password_that_is_shown_is_still_a_password(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Orders()) as server:
        await page.goto(f"{server.url}/form?secret=1")
        await _worker_is_idle(page)
        await page.evaluate("document.querySelector('[name=pin]').type = 'text'")
        await page.context.set_offline(True)
        await _order(page, "tea")
        await page.get_by_text("Not kept").wait_for()
        assert await page.get_by_label("Item").input_value() == "tea"
        await page.context.set_offline(False)
        await page.goto(f"{server.url}/form")
        assert await _stored(page) == []


async def test_a_page_of_a_remembered_user_keeps_no_form_as_a_guests(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders) as server:
        await page.goto(f"{server.url}/login/ada?remember=1")
        await page.goto(f"{server.url}/expire")
        await page.goto(f"{server.url}/form")
        await _worker_is_idle(page)
        await page.context.set_offline(True)
        await _order(page, "tea")
        await page.get_by_text("Not kept").wait_for()
        assert await page.get_by_label("Item").input_value() == "tea"
        assert await _stored(page) == []
        # An Inertia app learns with its next visit who it is for.
        await page.context.set_offline(False)
        await page.evaluate("document.dispatchEvent(new Event('inertia:navigate'))")
        await until(page, "karuPwa.queue({url: '/x'}).then(() => true, () => false)")
        assert "" not in {form["owner"] for form in await _stored(page)}


async def test_a_form_is_not_kept_without_a_worker(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    """As on a first visit whose connection breaks before the worker is there."""
    page, _, _ = browser_page
    context = await page.context.browser.new_context(service_workers="block")
    async with live_server(_options(tmp_path, _Orders())) as server:
        first = await context.new_page()
        await first.goto(f"{server.url}/form")
        message = await first.evaluate("karuPwa.queue({url: '/raw'}).catch(e => e.message)")
        assert "service worker" in message
        assert await first.get_by_text("Not kept").is_visible()
        await context.close()


async def test_two_tabs_cannot_go_over_the_limit(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Orders()):
        await _worker_is_idle(page)
        await page.context.set_offline(True)
        kept = await page.evaluate("""async () => {
          const add = () => karuPwa.queue({url: "/raw", method: "PUT"}).then(() => 1, () => 0);
          const all = await Promise.all(Array.from({length: 60}, add));
          return all.reduce((sum, one) => sum + one, 0);
        }""")
        assert kept == len(await _stored(page)) == 50


async def test_scripts_queue_forms_of_their_own(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Orders()) as server:
        await _worker_is_idle(page)
        assert await page.evaluate("karuPwa.connected()")
        await page.evaluate("""() => {
          window.heard = [];
          karuPwa.addEventListener("queue", ({ detail }) => heard.push(detail));
        }""")
        form_id = await page.evaluate(
            "karuPwa.queue({url: '/raw', method: 'PUT', data: {_token: 'x', a: [1]}})"
        )
        await page.wait_for_function("heard.length === 2")
        assert await page.evaluate("heard") == [
            {"id": form_id, "state": "waiting", "opens": None},
            {"id": form_id, "state": "sent", "opens": None},
        ]
        refused = "form => karuPwa.queue(form).then(() => null, error => error.message)"
        assert "this site" in await page.evaluate(refused, {"url": "https://example.com/"})
        assert "GET" in await page.evaluate(refused, {"url": "/raw", "method": "GET"})
        too_big = {"url": "/raw", "method": "PUT", "data": {"text": "x" * 1_000_001}}
        assert "room" in await page.evaluate(refused, too_big)
        assert "files" in await page.evaluate("""() => {
          const data = new FormData();
          data.append("file", new File(["x"], "x.txt"));
          return karuPwa.queue({url: "/raw", data}).catch(error => error.message);
        }""")
        await page.context.set_offline(True)
        assert not await page.evaluate("karuPwa.connected()")
        for _ in range(50):
            await page.evaluate("karuPwa.queue({url: '/raw', method: 'PUT'})")
        assert "room" in await page.evaluate(refused, {"url": "/raw", "method": "PUT"})
        await page.context.set_offline(False)
        await page.wait_for_function("karuPwa.state.queue.waiting === 0")

        # A page for everyone doesn't know whose the form would be.
        await page.goto(f"{server.url}/shared")
        await _worker_is_idle(page)
        assert "who is signed in" in await page.evaluate(refused, {"url": "/raw"})


async def test_a_page_of_before_another_login_keeps_nothing(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Orders()) as server:
        await page.goto(f"{server.url}/login/ada")
        await _worker_is_idle(page)
        other = await page.context.new_page()
        await other.goto(f"{server.url}/login/bob")
        await page.context.set_offline(True)
        message = await page.evaluate("karuPwa.queue({url: '/raw'}).catch(e => e.message)")
        assert "who is signed in" in message
        await page.context.set_offline(False)
        # An Inertia app stays on the same page, and learns who it is for with its next visit.
        await page.evaluate("document.dispatchEvent(new Event('inertia:navigate'))")
        mark = await other.evaluate("document.querySelector('meta[name=karu-user]').content")
        await until(page, "karuPwa.queue({url: '/form-gone'}).then(() => true, () => false)")
        assert {form["owner"] for form in await _stored(page)} == {mark}
        # The page itself, when it is still on the old login, stays filled in.
        await other.goto(f"{server.url}/form")
        await page.goto(f"{server.url}/login/ada")
        await other.context.set_offline(True)
        await _order(other, "tea")
        await other.get_by_text("Not kept").wait_for()
        assert await other.get_by_label("Item").input_value() == "tea"


async def test_old_forms_are_deleted(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders) as server:
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        await page.evaluate("""() => new Promise((resolve) => {
          const open = indexedDB.open("karu-pwa");
          open.onsuccess = () => {
            const change = open.result.transaction("forms", "readwrite");
            const store = change.objectStore("forms");
            store.getAll().onsuccess = ({ target }) => {
              for (const form of target.result)
                store.put({ ...form, created: form.created - 7 * 86400000 });
            };
            change.oncomplete = () => { open.result.close(); resolve(); };
          };
        })""")
        await page.context.set_offline(False)
        await page.goto(f"{server.url}/form")
        await _worker_is_idle(page)
        assert await _stored(page) == []
        assert orders.got == []


async def test_turning_the_app_off_deletes_the_forms(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Orders()) as server:
        port = server.port
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        await page.goto("about:blank")
    await page.context.set_offline(False)
    options = replace(_options(tmp_path, _Orders()), pwa=PWA(enabled=False))
    async with live_server(options, port=port) as server:
        await page.goto(f"{server.url}/form")
        await page.evaluate("navigator.serviceWorker.getRegistration().then(r => r?.update())")
        await until(
            page, "indexedDB.databases().then(all => all.every(({name}) => name !== 'karu-pwa'))"
        )


@pytest.mark.parametrize("query", ["item=coffee", "keep=1"])
async def test_a_form_that_changes_something_keeps_what_was_typed(
    query: str, tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders) as server:
        await page.goto(f"{server.url}/form?{query}")
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        assert await page.get_by_label("Item").input_value() == "tea"
        # Nothing was changed since, so this is no second order.
        await page.get_by_role("button", name="Order", exact=True).click()
        await _worker_is_idle(page)
        assert len(await _stored(page)) == 1
        await _order(page, "milk")
        await page.wait_for_function("karuPwa.state.queue.waiting === 2")

        await page.context.set_offline(False)
        await page.get_by_text("Sent", exact=True).wait_for()
        assert await page.get_by_label("Item").input_value() == "milk"
        assert [item for _, item, _ in orders.got] == ["tea", "milk"]


async def test_a_later_form_does_not_overtake_an_older_one(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders(busy=True)
    async with _site(tmp_path, page, orders) as server:
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        await page.context.set_offline(False)
        await _worker_is_idle(page)
        await _order(page, "milk")  # the server answers, but the first one still waits
        await page.wait_for_function("karuPwa.state.queue.waiting === 2")
        assert page.url == f"{server.url}/form"
        orders.busy = False
        await _order(page, "bread")  # sends the others first, and then goes out by itself
        await page.get_by_text("Saved bread").wait_for()
        assert [item for _, item, _ in orders.got] == ["tea", "milk", "bread"]


async def test_the_page_says_when_a_login_is_needed(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders) as server:
        await page.goto(f"{server.url}/login/ada")
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        await page.context.clear_cookies()
        await page.context.set_offline(False)
        await page.wait_for_function("karuPwa.state.queue.expired")
        assert len(await page.evaluate("karuPwa.queued()")) == 1  # it is still ada's page
        await page.evaluate("fetch('/login/bob')")
        assert await page.evaluate("karuPwa.queued()") == []  # and now it isn't, right away
        # An Inertia app stays on the same page when ada signs in again.
        await page.evaluate("fetch('/login/ada')")
        await page.evaluate("document.dispatchEvent(new Event('inertia:navigate'))")
        await page.wait_for_function("karuPwa.state.queue.waiting === 0")
        await _worker_is_idle(page)
        assert orders.got == [("ada", "tea", "plain")]
        await _order_offline(page, "milk")
        assert not await page.evaluate("karuPwa.state.queue.expired")


async def test_a_page_asks_again_when_only_the_server_was_away(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders(busy=True)
    await page.clock.install()
    async with _site(tmp_path, page, orders):
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        await page.context.set_offline(False)
        await _worker_is_idle(page)
        assert orders.got == []
        orders.busy = False
        await page.clock.fast_forward(60_000)
        await page.wait_for_function("karuPwa.state.queue.waiting === 0")
        assert [item for _, item, _ in orders.got] == ["tea"]


async def test_two_equal_orders_are_two(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Orders()) as server:
        await _worker_is_idle(page)
        for number in (1, 2):
            await _order_offline(page, "tea")
            await page.wait_for_function(f"karuPwa.state.queue.waiting === {number}")
        await page.context.set_offline(False)
        await page.goto(f"{server.url}/form?keep=1")
        await _worker_is_idle(page)
        for number in (1, 2):
            await _order_offline(page, "tea")
            await page.wait_for_function(f"karuPwa.state.queue.waiting === {number}")
            await page.evaluate("document.querySelector('form').reset()")


async def test_a_form_that_the_app_fails_with_does_not_hold_up_others(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders(broken="tea")
    async with _site(tmp_path, page, orders):
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        await _order_offline(page, "milk")
        await page.context.set_offline(False)
        for _ in range(5):
            await page.evaluate("dispatchEvent(new Event('online'))")
            await _worker_is_idle(page)
        await page.wait_for_function("karuPwa.state.queue.refused === 1")
        await _worker_is_idle(page)
        assert [item for _, item, _ in orders.got] == ["milk"]
        [form] = await page.evaluate("karuPwa.queued()")
        assert (form["data"]["item"], form["status"]) == ("tea", 500)


async def test_an_online_form_with_a_file_of_a_script_still_goes_out(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    orders = _Orders()
    async with _site(tmp_path, page, orders):
        await _worker_is_idle(page)
        await page.evaluate("""() => document.addEventListener("formdata", ({ formData }) =>
          formData.append("drawing", new File(["x"], "drawing.txt")))""")
        await _order(page, "tea")
        await page.get_by_text("Saved tea").wait_for()


async def test_a_page_goes_on_after_the_same_user_has_logged_in_again(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with _site(tmp_path, page, _Orders()) as server:
        await page.goto(f"{server.url}/login/ada")
        await _worker_is_idle(page)
        await page.evaluate("fetch('/login/ada')")  # as in another tab
        await page.evaluate("dispatchEvent(new Event('online'))")
        await _worker_is_idle(page)
        await _order_offline(page, "tea")
        assert len(await page.evaluate("karuPwa.queued()")) == 1
