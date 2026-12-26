"""Push notifications in a real browser: the worker shows them, and a button turns them on.

A push service can't be reached from here, so the browser's own subscription is a stand-in.
"""

from __future__ import annotations

import base64
import json
import re
import socket
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from karu import App
from karu.notification import PushAction, PushMessage
from karu.testing import live_server
from tests.push_helpers import PASSWORD, Browser, add_members, push_options

pytestmark = pytest.mark.e2e

type BrowserPage = tuple[Any, list[str], list[str]]

_SEND = """async ([method, path, body]) => {
  const token = document.cookie.match(/XSRF-TOKEN=([^;]*)/)[1];
  const response = await fetch(path, {method, body: JSON.stringify(body), headers: {
    "Content-Type": "application/json", "X-XSRF-TOKEN": decodeURIComponent(token)}});
  return response.status;
}"""

# Keeps the subscription in localStorage, as a browser does over page loads.
_STAND_IN = """(() => {
  const make = () => {
    const kept = JSON.parse(localStorage.getItem("stand-in"));
    if (!kept) return null;
    const bytes = Uint8Array.from(
      atob(kept.key.replaceAll("-", "+").replaceAll("_", "/")), (c) => c.charCodeAt(0));
    return {
      endpoint: kept.data.endpoint,
      options: { applicationServerKey: bytes.buffer },
      toJSON: () => kept.data,
      unsubscribe: async () => { localStorage.removeItem("stand-in"); return true; },
    };
  };
  PushManager.prototype.getSubscription = async () => make();
  PushManager.prototype.subscribe = async ({ applicationServerKey }) => {
    if (sessionStorage.getItem("no-push-service")) throw new Error("no push service");
    const data = __DATA__;
    localStorage.setItem("stand-in", JSON.stringify({ key: applicationServerKey, data }));
    return make();
  };
})()"""


class _Shop:
    def __init__(self, app: App, url: str) -> None:
        self.app, self.url = app, url

    async def devices(self) -> list[dict[str, Any]]:
        async with self.app.scope():
            return await self.app.db.table("push_subscriptions").get()


@asynccontextmanager
async def _shop(
    folder: Path, port: int | None = None, env: Mapping[str, str] | None = None
) -> AsyncGenerator[_Shop]:
    if port is None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    settings = {"DB_URL": f"sqlite:///{folder}/shop.db", "APP_URL": url, **(env or {})}
    app = App(push_options(settings))
    async with live_server(app, port=port):
        async with app.scope():
            await add_members(app)
        yield _Shop(app, url)


async def _ready(page: Any, url: str) -> None:
    await page.goto(url)
    await page.wait_for_function("navigator.serviceWorker.controller !== null")


async def _allow(page: Any, shop: _Shop) -> None:
    await page.context.grant_permissions(["notifications"], origin=shop.url)


async def _state(page: Any, state: str) -> None:
    await page.locator(f'[data-pwa-push="{state}"]').wait_for()


async def _log_in(page: Any, name: str) -> None:
    form = {"email": f"{name}@shop.test", "password": PASSWORD}
    assert await page.evaluate(_SEND, ["POST", "/login", form]) == 204


async def _deliver(page: Any, shop: _Shop, data: str) -> None:
    devtools = await page.context.new_cdp_session(page)
    found: list[str] = []
    devtools.on(
        "ServiceWorker.workerRegistrationUpdated",
        lambda event: found.extend(r["registrationId"] for r in event["registrations"]),
    )
    await devtools.send("ServiceWorker.enable")
    while not found:
        await page.wait_for_timeout(20)
    await devtools.send(
        "ServiceWorker.deliverPushMessage",
        {"origin": shop.url, "registrationId": found[0], "data": data},
    )
    await devtools.detach()


_SHOWN = """async () => {
  const registration = await navigator.serviceWorker.ready;
  for (let tries = 0; tries < 50; tries += 1) {
    const [shown] = await registration.getNotifications();
    if (shown) return {
      title: shown.title, body: shown.body, tag: shown.tag, icon: shown.icon, badge: shown.badge,
      actions: shown.actions.map((action) => action.title)};
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  return null;
}"""


async def _show(page: Any, shop: _Shop, data: str) -> dict[str, Any]:
    """Deliver ``data`` and return the notification that it makes."""
    for _ in range(5):
        await _deliver(page, shop, data)
        if shown := await page.evaluate(_SHOWN):
            return shown
        # Headless Chromium forgets a notification that is asked for in the moment it appears.
    pytest.fail("The worker showed no notification.")


_CLICK = """async ([tag, action]) => {
  const opened = [];
  // Only a person's click may open a window, so note what it would do.
  clients.openWindow = async (url) => { opened.push(url); };
  WindowClient.prototype.focus = async function () { opened.push(`focus ${this.url}`); };
  const [notification] = await registration.getNotifications({ tag });
  const event = new NotificationEvent("notificationclick", { notification, action });
  const work = [];
  event.waitUntil = (promise) => work.push(promise);
  dispatchEvent(event);
  await Promise.all(work);
  return [opened, (await registration.getNotifications({ tag })).length];
}"""


async def test_the_worker_shows_a_message_and_opens_its_page(
    tmp_path: Path, notifying_page: BrowserPage
) -> None:
    page, _, page_errors = notifying_page
    async with _shop(tmp_path) as shop:
        await _allow(page, shop)
        await _ready(page, f"{shop.url}/")
        worker = page.context.service_workers[0]
        message = PushMessage(
            "Order shipped",
            body="On its way",
            url="/orders/1",
            tag="order-1",
            badge=3,
            actions=(PushAction("Track", "/orders/2"),),
        )
        await worker.evaluate(
            "() => { self.navigator.setAppBadge = async (count) => { self.count = count; }; }"
        )
        shown = await _show(page, shop, message.encode(shop.app.urls).decode())
        assert (shown["title"], shown["body"], shown["tag"]) == (
            "Order shipped",
            "On its way",
            "order-1",
        )
        assert shown["actions"] == ["Track"]
        assert "/_karu/icons/icon-" in shown["icon"]
        assert "/_karu/icons/mono-" in shown["badge"]
        assert await worker.evaluate("self.count") == 3

        assert await worker.evaluate(_CLICK, ["order-1", ""]) == [[f"{shop.url}/orders/1"], 0]
        await _show(page, shop, message.encode(shop.app.urls).decode())
        assert await worker.evaluate(_CLICK, ["order-1", "0"]) == [[f"{shop.url}/orders/2"], 0]

        await page.goto(f"{shop.url}/orders/1")
        await _show(page, shop, message.encode(shop.app.urls).decode())
        opened, _ = await worker.evaluate(_CLICK, ["order-1", ""])
        assert opened == [f"focus {shop.url}/orders/1"]
    assert page_errors == []


async def test_the_worker_opens_no_other_site_and_survives_a_broken_message(
    tmp_path: Path, notifying_page: BrowserPage
) -> None:
    page, _, _ = notifying_page
    async with _shop(tmp_path) as shop:
        await _allow(page, shop)
        await _ready(page, f"{shop.url}/orders/9")
        worker = page.context.service_workers[0]
        for address in (
            "https://evil.example/",
            "javascript:alert(1)",
            "//evil.example",
            "http://[",
        ):
            notification = {"title": "Hello", "tag": "bad", "navigate": address}
            await _show(page, shop, json.dumps({"notification": notification}))
            assert await worker.evaluate(_CLICK, ["bad", ""]) == [[f"{shop.url}/"], 0]
        shown = await _show(page, shop, "not json")
        assert shown["title"] == shop.app.brand.name


async def test_the_button_turns_notifications_on_until_a_logout(
    tmp_path: Path, notifying_page: BrowserPage
) -> None:
    page, _, page_errors = notifying_page
    device = Browser("phone")
    await page.add_init_script(_STAND_IN.replace("__DATA__", json.dumps(device.data)))
    async with _shop(tmp_path) as shop:
        await _allow(page, shop)
        await _ready(page, f"{shop.url}/")
        await _state(page, "off")
        await _log_in(page, "ann")
        button = page.get_by_role("button", name="Notifications")
        await button.click()
        await _state(page, "on")
        assert await button.get_attribute("aria-pressed") == "true"
        assert await page.evaluate("karuPwa.state.push") == "on"
        status = page.get_by_role("status")
        assert await status.inner_text() == "Notifications are on for this device."
        assert len(await shop.devices()) == 1

        await button.click()
        await _state(page, "off")
        await page.wait_for_function("!document.cookie.includes('karu_push')")
        assert await shop.devices() == []
        assert await status.inner_text() == "Notifications are off for this device."

        await button.click()
        await _state(page, "on")
        await page.reload()
        await _state(page, "on")
        assert await page.evaluate(_SEND, ["POST", "/logout", {}]) == 204
        assert await shop.devices() == []
        await page.reload()
        await _state(page, "off")
        assert await page.evaluate("localStorage.getItem('stand-in')") is None
    assert page_errors == []


async def test_a_new_password_keeps_only_this_browser(
    tmp_path: Path, notifying_page: BrowserPage
) -> None:
    page, _, _ = notifying_page
    device = Browser("phone")
    await page.add_init_script(_STAND_IN.replace("__DATA__", json.dumps(device.data)))
    async with _shop(tmp_path) as shop:
        await _allow(page, shop)
        await _ready(page, f"{shop.url}/")
        await _log_in(page, "ann")
        await page.get_by_role("button", name="Notifications").click()
        await _state(page, "on")
        async with shop.app.scope():
            ann = await shop.app.users.find_by_id(1)
            await shop.app.push.subscribe(ann, Browser("stolen").data)
        assert len(await shop.devices()) == 2
        assert await page.evaluate(_SEND, ["POST", "/password", {}]) == 204
        async with page.expect_response(re.compile("/push-subscriptions$")):
            await page.reload()
        await _state(page, "on")
        assert len(await shop.devices()) == 1


async def test_a_changed_app_key_subscribes_the_browser_again(
    tmp_path: Path, notifying_page: BrowserPage
) -> None:
    page, _, _ = notifying_page
    device = Browser("phone")
    await page.add_init_script(_STAND_IN.replace("__DATA__", json.dumps(device.data)))
    keys = [f"base64:{base64.b64encode(bytes([n]) * 32).decode()}" for n in (1, 2)]
    async with _shop(tmp_path, env={"APP_KEY": keys[0]}) as shop:
        port = int(shop.url.rpartition(":")[2])
        await _allow(page, shop)
        await _ready(page, f"{shop.url}/")
        await _log_in(page, "ann")
        await page.get_by_role("button", name="Notifications").click()
        await _state(page, "on")
        first = shop.app.push.public_key
        assert [row["server_key"] for row in await shop.devices()] == [first]
    changed = {"APP_KEY": keys[1], "APP_PREVIOUS_KEYS": keys[0]}
    async with _shop(tmp_path, port, changed) as shop:
        assert shop.app.push.public_key != first
        # The sessions were in memory, so the new key has to wait for a login.
        async with page.expect_response(re.compile("/push-subscriptions$")) as refused:
            await page.goto(f"{shop.url}/")
        assert (await refused.value).status == 401
        await _log_in(page, "ann")
        async with page.expect_response(re.compile("/push-subscriptions$")):
            await page.goto(f"{shop.url}/")
        await _state(page, "on")
        assert [row["server_key"] for row in await shop.devices()] == [shop.app.push.public_key]


async def test_a_subscription_that_the_browser_lost_is_made_again(
    tmp_path: Path, notifying_page: BrowserPage
) -> None:
    page, _, page_errors = notifying_page
    await page.add_init_script(_STAND_IN.replace("__DATA__", json.dumps(Browser("phone").data)))
    async with _shop(tmp_path) as shop:
        await _allow(page, shop)
        await _ready(page, f"{shop.url}/")
        await _log_in(page, "ann")
        await page.get_by_role("button", name="Notifications").click()
        await _state(page, "on")

        # As after a change of the key, when the push service can't be reached at that moment.
        await page.evaluate("""() => {
          localStorage.removeItem("stand-in");
          sessionStorage.setItem("no-push-service", "1");
        }""")
        await page.reload()
        await _state(page, "off")
        await page.evaluate("sessionStorage.removeItem('no-push-service')")
        async with shop.app.scope():
            await shop.app.db.table("push_subscriptions").delete()
        await page.reload()
        await _state(page, "on")
        assert await page.evaluate("localStorage.getItem('stand-in')") is not None
        assert len(await shop.devices()) == 1
    assert page_errors == []


async def test_turned_off_without_a_connection_it_stays_off(
    tmp_path: Path, notifying_page: BrowserPage
) -> None:
    page, _, _ = notifying_page
    await page.add_init_script(_STAND_IN.replace("__DATA__", json.dumps(Browser("phone").data)))
    async with _shop(tmp_path) as shop:
        await _allow(page, shop)
        await _ready(page, f"{shop.url}/")
        await _log_in(page, "ann")
        await page.get_by_role("button", name="Notifications").click()
        await _state(page, "on")
        await page.evaluate("""async () => {
          const real = window.fetch;
          window.fetch = async () => { throw new TypeError("offline"); };
          await karuPwa.disablePush();
          window.fetch = real;
        }""")
        await _state(page, "off")
        assert "karu_push" not in await page.evaluate("document.cookie")
        await page.reload()
        await _state(page, "off")
        assert await page.evaluate("localStorage.getItem('stand-in')") is None


async def test_a_browser_that_says_no_disables_the_button(
    tmp_path: Path, notifying_page: BrowserPage
) -> None:
    page, _, _ = notifying_page
    async with _shop(tmp_path) as shop:
        await _ready(page, f"{shop.url}/")
        await _state(page, "off")
        button = page.get_by_role("button", name="Notifications")
        await button.click()  # headless Chromium says no without asking anyone
        await _state(page, "blocked")
        assert await button.is_disabled()
        await page.get_by_text("Notifications are blocked. Allow them for this site").wait_for()
        assert await page.evaluate("karuPwa.enablePush()") is False


async def test_the_button_stays_hidden_where_push_does_not_exist(
    tmp_path: Path, notifying_page: BrowserPage
) -> None:
    page, _, _ = notifying_page
    await page.add_init_script("delete window.PushManager")
    async with _shop(tmp_path) as shop:
        await _ready(page, f"{shop.url}/")
        assert await page.evaluate("karuPwa.state.push") == "unsupported"
        assert await page.locator("[data-pwa-push]").is_hidden()
        assert await page.evaluate("karuPwa.enablePush()") is False


async def test_the_page_says_why_notifications_stay_off(
    tmp_path: Path, notifying_page: BrowserPage
) -> None:
    page, _, _ = notifying_page
    await page.add_init_script(_STAND_IN.replace("__DATA__", json.dumps(Browser("phone").data)))
    async with _shop(tmp_path) as shop:
        await _allow(page, shop)
        await _ready(page, f"{shop.url}/")
        await page.evaluate("""() => {
          const own = Object.assign(document.createElement("p"), { id: "own" });
          own.dataset.pwaPushStatus = "";
          document.querySelector("[data-pwa-push-status]").replaceWith(own);
        }""")
        await _state(page, "off")
        button = page.get_by_role("button", name="Notifications")
        await button.click()  # nobody is logged in, so the server refuses the device
        await page.locator("#own", has_text="That didn't work.").wait_for()

        # The person closes the question of the browser without an answer.
        await page.evaluate("""() => {
          Object.defineProperty(Notification, "permission", { get: () => "default" });
          Notification.requestPermission = async () => "default";
        }""")
        await button.click()
        await page.locator("#own", has_text="they were not allowed").wait_for()
        assert await page.locator("[data-pwa-push-status]").count() == 1
