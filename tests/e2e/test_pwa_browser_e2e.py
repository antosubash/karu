"""An app with ``Options(pwa=PWA())`` in a real browser: installing, and without a connection."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from karu import Options, Routes
from karu.pwa import PWA
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.testing import live_server
from karu.view import view
from karu.web import Request, Response, html, redirect

pytestmark = pytest.mark.e2e

type BrowserPage = tuple[Any, list[str], list[str]]

_LAYOUT = """<!doctype html><html lang="{{ lang or 'en' }}"><head><title>{{ title }}</title>
{{ pwa_head() }}</head><body><h1>{{ title }}</h1>
<button data-pwa-install hidden>Install</button>
<p data-pwa-install-help hidden>Use the share menu</p>
<p data-pwa-offline hidden>No connection</p></body></html>"""

_STORED = """async () => {
  const found = [];
  for (const name of await caches.keys())
    for (const request of await (await caches.open(name)).keys())
      found.push(new URL(request.url).pathname + new URL(request.url).search);
  return found;
}"""


def _page(title: str, **headers: str) -> Callable[[Request], Awaitable[Response]]:
    async def show(request: Request) -> Response:
        lang = request.query_params.get("lang")
        response = view("layout", {"title": title, "lang": lang})
        for name, value in headers.items():
            response = response.with_header(name.replace("_", "-"), value)
        return response

    return show


def _options(
    tmp_path: Path, pwa: PWA | None = None, about: Any = None, more: Any = None
) -> Options:
    views = tmp_path / "views"
    views.mkdir(exist_ok=True)
    (views / "layout.html").write_text(_LAYOUT, encoding="utf-8")

    async def away(_request: Request) -> Response:
        return redirect("/about")

    def web(router: Router) -> None:
        public = _page("About us", Cache_Control="public, max-age=60")
        router.get("/about", about or public).shareable()
        router.get("/plain", _page("No header"))
        router.get("/cookie", _page("By cookie", Cache_Control="public", Vary="Cookie"))
        router.get("/away", away)
        if more is not None:
            more(router)
        router.middleware(EncryptCookies(), StartSession(), ValidateCSRFToken()).group(
            lambda group: group.get("/account", _page("My account", Cache_Control="public"))
        )

    return Options(pwa=pwa or PWA(), views_path=str(views), routes=Routes(web=web))


async def _controlled(page: Any, url: str) -> None:
    """Open ``url`` and wait until the service worker looks after the page."""
    await page.goto(url)
    await page.evaluate("navigator.serviceWorker.ready")
    await page.wait_for_function("navigator.serviceWorker.controller !== null")


async def _heading(page: Any, url: str) -> str:
    await page.goto(url)
    return await page.get_by_role("heading").inner_text()


async def test_the_browser_finds_the_app_installable(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, console_errors, page_errors = browser_page
    async with live_server(_options(tmp_path)) as server:
        await _controlled(page, f"{server.url}/plain")
        devtools = await page.context.new_cdp_session(page)
        found = await devtools.send("Page.getAppManifest")
        assert found["errors"] == []
        manifest = json.loads(found["data"])
        problems = (await devtools.send("Page.getInstallabilityErrors"))["installabilityErrors"]
        assert [p for p in problems if p["errorId"] != "in-incognito"] == []
        for icon in manifest["icons"]:
            width = await page.evaluate(
                "async (url) => (await createImageBitmap(await (await fetch(url)).blob())).width",
                icon["src"],
            )
            assert icon["sizes"] == f"{width}x{width}"
    assert console_errors == page_errors == []


async def test_without_a_connection_only_public_pages_show(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, page_errors = browser_page
    async with live_server(_options(tmp_path)) as server:
        await _controlled(page, f"{server.url}/plain?lang=ar")
        for path in ("/about", "/account", "/cookie", "/plain", "/away"):
            await page.goto(server.url + path)
        assert await page.locator("[data-pwa-offline]").is_hidden()
        stored = await page.evaluate(_STORED)
        assert "/about" in stored
        assert not {"/account", "/cookie", "/plain", "/away"} & set(stored)

        await page.context.set_offline(True)
        assert await _heading(page, f"{server.url}/about") == "About us"
        assert await page.locator("[data-pwa-offline]").is_visible()
        for path in ("/account", "/cookie", "/plain", "/away", "/never-seen"):
            assert await _heading(page, server.url + path) == "You are offline"
            assert page.url == server.url + path

        await page.goto(f"{server.url}/account")
        await page.context.set_offline(False)  # the page notices by itself
        await page.get_by_role("heading", name="My account").wait_for()
    assert page_errors == []


async def test_a_page_that_is_no_longer_public_is_forgotten(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    header = {"Cache_Control": "public"}

    async def about(request: Request) -> Response:
        return await _page("About us", **header)(request)

    async with live_server(_options(tmp_path, about=about)) as server:
        await _controlled(page, f"{server.url}/plain")
        await page.goto(f"{server.url}/about")
        await page.wait_for_function(f"({_STORED})().then(all => all.includes('/about'))")
        header["Cache_Control"] = "no-store"
        await page.goto(f"{server.url}/about")
        await page.wait_for_function(f"({_STORED})().then(all => !all.includes('/about'))")


async def test_turning_it_off_removes_the_worker(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    async with live_server(_options(tmp_path)) as server:
        port = server.port
        await _controlled(page, f"{server.url}/about")
    async with live_server(_options(tmp_path, PWA(enabled=False)), port=port) as server:
        await page.goto(f"{server.url}/about")
        await page.evaluate("navigator.serviceWorker.getRegistration().then(r => r?.update())")
        await page.wait_for_function(
            "navigator.serviceWorker.getRegistrations().then(all => all.length === 0)"
        )
        await page.wait_for_function("caches.keys().then(names => names.length === 0)")


async def test_the_install_button_shows_when_the_browser_offers_it(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with live_server(_options(tmp_path)) as server:
        await page.goto(f"{server.url}/plain")
        button = page.get_by_role("button", name="Install")
        assert await button.count() == 0
        await page.evaluate("""() => {
            const event = new Event("beforeinstallprompt", {cancelable: true});
            event.prompt = async () => { window.asked = true; };
            event.userChoice = Promise.resolve({outcome: "accepted"});
            dispatchEvent(event);
        }""")
        await button.click()
        assert await page.evaluate("window.asked")
        assert await button.count() == 0
        assert await page.locator("[data-pwa-install-help]").is_hidden()


async def test_a_page_in_a_frame_is_asked_for_once(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    asked: list[str] = []

    async def frame(_request: Request) -> Response:
        asked.append("frame")
        return html("<h1>Inside</h1>")

    async def host(_request: Request) -> Response:
        return html('<iframe src="/frame"></iframe>')

    def more(router: Router) -> None:
        router.get("/frame", frame)
        router.get("/host", host)

    async with live_server(_options(tmp_path, more=more)) as server:
        await _controlled(page, f"{server.url}/plain")
        await page.goto(f"{server.url}/host")
        await page.frame_locator("iframe").get_by_role("heading").wait_for()
        await page.goto(f"{server.url}/plain")
    assert asked == ["frame"]


async def test_the_offline_page_opens_when_the_server_is_back(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with live_server(_options(tmp_path)) as server:
        port = server.port
        await _controlled(page, f"{server.url}/plain")
    assert await _heading(page, f"{server.url}/plain") == "You are offline"
    async with live_server(_options(tmp_path), port=port):
        await page.get_by_role("heading", name="No header").wait_for(timeout=20_000)


async def test_files_are_kept_apart_from_pages_and_stay_current(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    text = "one"

    async def notes(_request: Request) -> Response:
        return Response(body=text.encode(), media_type="text/css")

    async def picture(_request: Request) -> Response:
        return Response(body=b"<svg/>", media_type="image/svg+xml").with_header(
            "Cache-Control", "public"
        )

    async def report(_request: Request) -> Response:
        return (
            Response(body=b"<p>", media_type="text/html")
            .with_header("Cache-Control", "public")
            .with_header("Content-Disposition", 'attachment; filename="a.html"')
        )

    def more(router: Router) -> None:
        router.get("/notes.css", notes)
        router.get("/picture/{number}", picture)
        router.get("/report", report)

    load = """(url) => new Promise((done) => {
      const link = Object.assign(document.createElement("link"), {rel: "stylesheet", href: url});
      link.onload = link.onerror = done;
      document.head.append(link);
    })"""
    kept = """async () => {
      const name = (await caches.keys()).find((name) => name.startsWith("karu-shell-"));
      return (await (await caches.open(name)).match("/notes.css")).text();
    }"""
    async with live_server(_options(tmp_path, PWA(precache=("/notes.css",)), more=more)) as server:
        await _controlled(page, f"{server.url}/plain")
        assert await page.evaluate(kept) == "one"
        text = "two"
        await page.evaluate(load, "/notes.css")
        await page.wait_for_function(f"({kept})().then((text) => text === 'two')")

        await page.goto(f"{server.url}/about")
        await page.evaluate("""() => Promise.all(Array.from({length: 120}, (_, number) =>
            new Promise((done) => {
              const image = new Image();
              image.onload = image.onerror = done;
              image.src = `/picture/${number}`;
            })))""")
        async with page.expect_download():
            await page.evaluate("location.href = '/report'")
        stored = await page.evaluate(_STORED)
        assert "/about" in stored
        assert "/report" not in stored


async def test_an_inertia_visit_goes_by_the_address_that_is_open_now(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    visit = """async (url) => {
      try {
        const answer = await fetch(url, { headers: { "X-Inertia": "true" } });
        return [answer.status, new URL(answer.headers.get("X-Inertia-Location")).pathname];
      } catch { return null; }
    }"""
    async with live_server(_options(tmp_path)) as server:
        await _controlled(page, f"{server.url}/about")
        await page.goto(f"{server.url}/about")
        await page.evaluate("history.pushState({}, '', '/plain')")
        await page.context.set_offline(True)
        assert await page.evaluate(visit, "/about") == [409, "/about"]
        await page.evaluate("history.pushState({}, '', '/about')")
        assert await page.evaluate(visit, "/about") is None
        assert await page.evaluate(visit, "/never-seen") is None


async def test_the_offline_page_does_not_load_again_and_again(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page

    async def failing(request: Request) -> Response:
        # What the worker shows when only this page fails and the server answers otherwise.
        assert request.app.pwa is not None
        return request.app.pwa.offline_page()

    def more(router: Router) -> None:
        router.get("/failing", failing)

    async with live_server(_options(tmp_path, more=more)) as server:
        await _controlled(page, f"{server.url}/plain")
        loads: list[str] = []
        page.on("load", lambda _page: loads.append(page.url))
        await page.goto(f"{server.url}/offline")
        await page.wait_for_timeout(4_000)
        assert len(loads) == 1

        loads.clear()
        await page.goto(f"{server.url}/failing")
        await page.wait_for_timeout(9_000)
        assert 2 <= len(loads) <= 3  # each new try waits longer than the one before
