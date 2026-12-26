"""Files that another app shares, in a real browser: the worker keeps them for the page."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from browser_helpers import until
from pwa_helpers import LoginRoutes, People

from karu import Options, Routes
from karu.pwa import PWA, ShareTarget
from karu.routing import Router
from karu.testing import live_server
from karu.view import view
from karu.web import Request, Response, text

pytestmark = pytest.mark.e2e

type BrowserPage = tuple[Any, list[str], list[str]]

# The first form is what the share menu of a device does.
_PAGE = """<!doctype html><html lang="en"><head><title>Share</title>{{ pwa_head() }}</head><body>
<form method="post" action="/_karu/pwa/share" enctype="multipart/form-data" id="menu">
<input name="title" value="Holiday"><input name="text" value="At the sea &amp; more">
<input name="url" value=""><input type="file" name="files" multiple></form>
{% if upload %}<form method="post" action="/photos" enctype="multipart/form-data" id="upload">
{{ csrf_field() }}<input type="file" name="photos" multiple data-pwa-shared-files>
<button>Upload</button></form>
<form method="post" action="/share">{{ csrf_field() }}<input name="title" value="Mine">
<button>Confirm</button></form>{% endif %}</body></html>"""

_COUNT = """() => new Promise((resolve) => {
  const open = indexedDB.open("karu-pwa");
  open.onsuccess = () => {
    const all = open.result.transaction("files").objectStore("files").count();
    all.onsuccess = () => { open.result.close(); resolve(all.result); };
  };
})"""

_NAMES = "(await karuPwa.sharedFiles()).map(file => file.name)"


def _options(tmp_path: Path) -> Options:
    (tmp_path / "share.html").write_text(_PAGE, encoding="utf-8")

    async def show(request: Request) -> Response:
        return view("share", {"upload": request.path == "/share"})

    async def store(request: Request) -> Response:
        photos = await request.files("photos")
        return text(" ".join([f"{p.filename}={(await p.read()).decode()}" for p in photos]))

    async def confirm(request: Request) -> Response:
        return text(f"Saved {(await request.form())['title']}")

    def add(group: Router) -> None:
        group.post("/share", confirm)
        group.get("/form", show)
        group.get("/share", show)
        group.post("/photos", store)

    return Options(
        pwa=PWA(share_target=ShareTarget("/share", files=("text/*",))),
        users=People(),
        views_path=str(tmp_path),
        routes=Routes(web=LoginRoutes(add)),
    )


async def _share(page: Any, url: str, *names: str) -> None:
    await page.goto(f"{url}/form")
    await page.wait_for_function("navigator.serviceWorker.controller !== null")
    files = [
        {"name": name, "mimeType": "text/plain", "buffer": name.upper().encode()} for name in names
    ]
    await page.locator("#menu input[type=file]").set_input_files(files)
    async with page.expect_navigation(url="**/share?**"):
        await page.evaluate("document.querySelector('#menu').submit()")


async def test_the_page_gets_the_files_once(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, page_errors = browser_page
    async with live_server(_options(tmp_path)) as server:
        await _share(page, server.url, "a.txt", "b.txt")
        query = await page.evaluate("Object.fromEntries(new URLSearchParams(location.search))")
        assert (query["title"], query["text"]) == ("Holiday", "At the sea & more")
        assert "url" not in query
        await page.wait_for_function("document.querySelector('[data-pwa-shared-files]').files[1]")
        assert await page.evaluate(_COUNT) == 0
        shared = page.url
        await page.get_by_role("button", name="Upload").click()
        await page.get_by_text("a.txt=A.TXT b.txt=B.TXT").wait_for()

        await page.goto(shared)
        assert await page.evaluate(f"async () => {_NAMES}") == []
    assert page_errors == []


async def test_a_script_can_ask_for_the_files(tmp_path: Path, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    async with live_server(_options(tmp_path)) as server:
        await _share(page, server.url)
        assert "shared=" not in page.url  # nothing but text
        assert await page.evaluate(f"async () => {_NAMES}") == []
        await _share(page, server.url, "a.txt")
        assert await page.evaluate(f"async () => {_NAMES}") == ["a.txt"]
        assert await page.evaluate(f"async () => {_NAMES}") == ["a.txt"]  # on the same page


async def test_a_form_of_the_app_can_be_sent_to_the_same_address(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    async with live_server(_options(tmp_path)) as server:
        await _share(page, server.url, "a.txt")
        await page.get_by_role("button", name="Confirm").click()
        await page.get_by_text("Saved Mine").wait_for()


async def test_files_that_are_too_large_are_not_kept(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    send = """sizes => {
      const list = new DataTransfer();
      for (const size of sizes) list.items.add(new File([new Uint8Array(size)], `${size}.txt`));
      document.querySelector("#menu input[type=file]").files = list.files;
      document.querySelector("#menu").submit();
    }"""
    async with live_server(_options(tmp_path)) as server:
        for sizes, kept in (([30_000_000], 1), ([30_000_000, 21_000_000], 1), ([25_000_000], 1)):
            await page.goto(f"{server.url}/form")
            await page.wait_for_function("navigator.serviceWorker.controller !== null")
            await page.context.set_offline(True)  # so that no page takes them
            async with page.expect_navigation(url="**/share?**"):
                await page.evaluate(send, sizes)
            assert ("shared=" in page.url) == (len(sizes) == 1)
            assert await page.evaluate(_COUNT) == kept
            await page.goto("about:blank")  # or the offline page opens the wanted one
            await page.context.set_offline(False)


@pytest.mark.parametrize("ending", ["logout", "hour"])
async def test_files_nobody_took_are_deleted(
    tmp_path: Path, browser_page: BrowserPage, ending: str
) -> None:
    page, _, _ = browser_page
    async with live_server(_options(tmp_path)) as server:
        await page.goto(f"{server.url}/login/ada")
        await page.wait_for_function("navigator.serviceWorker.controller !== null")
        await page.context.set_offline(True)  # so the page that would take them can't open
        files = [{"name": "a.txt", "mimeType": "text/plain", "buffer": b"A"}]
        await page.locator("#menu input[type=file]").set_input_files(files)
        async with page.expect_navigation(url="**/share?**"):
            await page.evaluate("document.querySelector('#menu').submit()")
        assert await page.get_by_role("heading").inner_text() == "You are offline"
        assert await page.evaluate(_COUNT) == 1
        if ending == "logout":
            assert (await page.context.request.get(f"{server.url}/logout")).ok
        else:
            await page.evaluate("""() => new Promise((resolve) => {
              const open = indexedDB.open("karu-pwa");
              open.onsuccess = () => {
                const change = open.result.transaction("files", "readwrite");
                const store = change.objectStore("files");
                store.getAll().onsuccess = ({ target }) => {
                  for (const share of target.result)
                    store.put({ ...share, created: share.created - 3600000 });
                };
                change.oncomplete = () => { open.result.close(); resolve(); };
              };
            })""")
        other = await page.context.new_page()
        await page.close()
        await other.context.set_offline(False)
        await other.goto(f"{server.url}/form")
        await until(other, f"({_COUNT})().then(count => count === 0)")
