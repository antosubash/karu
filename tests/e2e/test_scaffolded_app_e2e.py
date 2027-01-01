"""New apps in a real browser: the look of `--jinja`, and the login of `--auth`."""

from __future__ import annotations

import asyncio
import html
import os
import re
import socket
import subprocess
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
from browser_helpers import (
    BUTTON_WITH_ANOTHER_ACCENT,
    HEX_COLORS,
    assert_error_page,
    assert_mobile_first,
    is_ci,
    under_a_notch,
)

from karu.docs import read_doc
from karu.scaffold import scaffold_app

STARTER = Path(__file__).resolve().parents[2] / "starter"

type BrowserPage = tuple[Any, list[str], list[str]]

_CONTROLS = """
<label><input id="box" type="checkbox"> Remember me</label>
<label><input id="choice" type="radio"> 9:00</label>
"""

_LINKS = """
<a id="link" class="button" href="#">Book</a> <button id="submit">Save</button>
<button id="plain" class="plain">Plain</button>
<label id="label" class="plain"><input type="checkbox"> Mine</label>
"""


@asynccontextmanager
async def _served(target: Path) -> AsyncGenerator[tuple[str, Path]]:
    """Serve a new app the way its README says. Yields its address and what it prints."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_", "DB_"))}
    env["APP_URL"] = url
    output = target / "serve.log"
    with output.open("wb") as log:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "main.py", "serve", f"--port={port}",
            cwd=target, env=env, stdout=log, stderr=log,
        )  # fmt: skip
        try:
            async with asyncio.timeout(30), httpx2.AsyncClient() as http:
                while True:
                    try:
                        (await http.get(f"{url}/up")).raise_for_status()
                        break
                    except httpx2.TransportError:
                        assert process.returncode is None, output.read_text()
                        await asyncio.sleep(0.1)
            yield url, output
        finally:
            if process.returncode is None:
                process.terminate()
            await process.wait()


@pytest.fixture
async def ssr_app(tmp_path: Path) -> AsyncGenerator[str]:
    target = scaffold_app("clinic", dest_dir=tmp_path, ssr=True)
    async with _served(target) as (url, _output):
        yield url


_STORED = """async () => {
  const found = [];
  for (const name of await caches.keys())
    for (const request of await (await caches.open(name)).keys())
      found.push(new URL(request.url).pathname);
  return found;
}"""

_OFFER_TO_INSTALL = """() => {
  const event = new Event("beforeinstallprompt", {cancelable: true});
  event.prompt = async () => { window.asked = true; };
  event.userChoice = Promise.resolve({outcome: "accepted"});
  dispatchEvent(event);
}"""


_REFUSE_LOGOUT = """() => {
  window.karuPwa ??= new EventTarget();
  window.karuPwa.confirmLogout = async () => { window.asked = true; return false; };
}"""


def _run(target: Path, *command: str) -> None:
    done = subprocess.run(  # noqa: S603
        command, cwd=target, capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr


def _build_react(target: Path) -> None:
    """Check and build the frontend with the packages of the starter, which are the same."""
    modules = STARTER / "node_modules"
    if not modules.is_dir():
        if is_ci():
            pytest.fail("run `pnpm --dir starter install` first")
        pytest.skip("the starter's packages are not installed")
    (target / "node_modules").symlink_to(modules)
    _run(target, "node", "node_modules/typescript/bin/tsc", "--noEmit")
    _run(target, "node", "node_modules/vite/bin/vite.js", "build")


async def _mailed_link(output: Path, path: str) -> str:
    """The newest link to ``path`` in the mails, which the app prints."""
    async with asyncio.timeout(10):
        while not (
            found := re.findall(rf"http://[\w.:]+{re.escape(path)}[^\s\"\\]*", output.read_text())
        ):
            await asyncio.sleep(0.1)
    return html.unescape(found[-1])


async def _fits_every_screen(page: Any, url: str) -> None:
    """The pages where people arrive, from a small phone to a desktop."""
    for path in ("/", "/login", "/register"):
        await page.goto(url + path)
        for width, height in ((320, 640), (390, 844), (844, 390), (820, 1180), (1280, 800)):
            await assert_mobile_first(
                page, width=width, height=height, touch_selectors=("header a", "main form button")
            )
            heading = await page.get_by_role("heading", level=1).bounding_box()
            assert heading["x"] >= 16
            if (
                path != "/"
            ):  # the form is below the panel on a phone, and beside it from a tablet up
                panel = await page.get_by_role("banner").bounding_box()
                beside = heading["x"] >= panel["x"] + panel["width"]
                assert beside is (width >= 640), (path, width)
        await page.set_viewport_size({"width": 844, "height": 390})
        await under_a_notch(page, left=47, right=47)
        assert (await page.get_by_role("banner").locator("a").first.bounding_box())["x"] >= 47
        button = await page.get_by_role("main").locator("form button").last.bounding_box()
        assert button["x"] + button["width"] <= 844 - 47
        await under_a_notch(page)
    await page.set_viewport_size({"width": 390, "height": 844})


@pytest.mark.e2e
@pytest.mark.parametrize("ssr", [False, True], ids=["react", "ssr"])
async def test_the_ready_made_login(tmp_path: Path, browser_page: BrowserPage, ssr: bool) -> None:
    target = scaffold_app("clinic", dest_dir=tmp_path, ssr=ssr, auth=True)
    if not ssr:
        await asyncio.to_thread(_build_react, target)
    await asyncio.to_thread(_run, target, sys.executable, "main.py", "migrate")
    page, _, page_errors = browser_page
    await page.set_viewport_size({"width": 390, "height": 844})

    async def fill(**fields: str) -> None:
        for label, value in fields.items():
            await page.get_by_label(label.replace("_", " "), exact=True).fill(value)

    async def press(button: str) -> None:
        await page.get_by_role("main").get_by_role("button", name=button, exact=True).click()

    async with _served(target) as (url, output):
        await _fits_every_screen(page, url)
        await page.goto(url)
        await page.get_by_role("link", name="Sign up").click()
        await fill(Name="Ada", Email="Ada@example.com", Password="short", Password_again="short")
        await press("Sign up")
        await page.get_by_role("alert").wait_for()
        assert await page.get_by_label("Email", exact=True).input_value() == "Ada@example.com"
        await fill(Password="correct horse", Password_again="correct horse")
        await press("Sign up")
        await page.get_by_role("heading", name="Check your mail").wait_for()

        await page.goto(await _mailed_link(output, "/verify-email/"))
        await page.get_by_role("heading", name="Hello, Ada").wait_for()
        assert await page.evaluate("document.documentElement.scrollWidth") == 390
        await under_a_notch(page, top=47)
        home = page.get_by_role("banner").get_by_role("link").first
        assert (await home.bounding_box())["y"] >= 47
        await under_a_notch(page)
        if not ssr:  # a "no" to the question about unsent forms keeps the user logged in
            await page.evaluate(_REFUSE_LOGOUT)
            sent: list[str] = []
            page.on("request", lambda request: sent.append(request.method))
            await page.get_by_role("button", name="Log out").click()
            await page.wait_for_function("window.asked === true")
            await page.wait_for_timeout(500)
            assert "DELETE" not in sent
            await page.reload()
        await page.get_by_role("button", name="Log out").click()
        await page.get_by_role("link", name="Log in").click()

        await page.get_by_role("link", name="Forgot your password?").click()
        # The login page has an Email field too, so wait until it is gone.
        await page.get_by_role("heading", name="Forgot your password?").wait_for()
        await fill(Email="ada@example.com")
        await press("Send me a link")
        await page.get_by_role("status").wait_for()
        await page.goto(await _mailed_link(output, "/reset-password?"))
        await fill(Password="another horse", Password_again="another horse")
        await press("Change password")
        await page.get_by_role("status").get_by_text("Your password is changed.").wait_for()

        await fill(Email="ada@example.com", Password="correct horse")
        show = page.get_by_role("button", name="Show password")
        password = page.get_by_label("Password", exact=True)
        await show.click()
        assert await password.get_attribute("type") == "text"
        assert await show.get_attribute("aria-pressed") == "true"
        assert await password.evaluate("e => [e.autocapitalize, e.spellcheck]") == ["none", False]
        await show.click()
        assert await password.get_attribute("type") == "password"
        await press("Log in")
        await page.get_by_role("alert").get_by_text("These credentials").wait_for()
        assert await page.get_by_label("Email", exact=True).input_value() == "ada@example.com"
        await page.wait_for_function("document.querySelector('[type=password]').value === ''")
        await fill(Password="another horse")
        await page.get_by_label("Remember me").check()
        await press("Log in")
        await page.get_by_role("heading", name="Hello, Ada").wait_for()
        cookies = {cookie["name"] for cookie in await page.context.cookies()}
        assert "karu_remember" in cookies
    assert not page_errors


@pytest.mark.e2e
async def test_a_new_app_fits_a_phone(ssr_app: str, browser_page: BrowserPage) -> None:
    page, _, page_errors = browser_page
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto(ssr_app)

    for selector in ("h1", ".card", ".brand"):
        box = await page.locator(selector).bounding_box()
        assert box["x"] >= 16, selector
        assert box["x"] + box["width"] <= 390 - 16, selector
    assert await page.evaluate("document.documentElement.scrollWidth") == 390

    await page.locator("form").evaluate(
        "(form, html) => form.insertAdjacentHTML('beforeend', html)", _CONTROLS
    )
    for selector in ("#box", "#choice"):
        control = await page.locator(selector).bounding_box()
        label = await page.locator(f"label:has({selector})").bounding_box()
        assert control["width"] < 24, selector
        assert control["height"] < 24, selector
        assert label["height"] >= 44, selector
    button = page.get_by_role("button", name="Say hello")
    assert (await button.bounding_box())["height"] >= 44

    await under_a_notch(page, top=47)
    assert (await page.locator(".brand").bounding_box())["y"] >= 47
    await page.get_by_label("Your name").fill("Ada" * 30)
    await page.get_by_role("button", name="Say hello").click()
    await page.get_by_role("status").wait_for()
    assert await page.evaluate("document.documentElement.scrollWidth") == 390
    assert not page_errors


@pytest.mark.e2e
async def test_an_error_is_shown_at_its_field(ssr_app: str, browser_page: BrowserPage) -> None:
    page, _, _ = browser_page
    await page.goto(ssr_app)
    field = page.get_by_label("Your name")
    border = "node => getComputedStyle(node).borderTopColor"
    before = await field.evaluate(border)
    await page.get_by_role("button", name="Say hello").click()
    await page.locator("#name-error").wait_for()
    assert await field.get_attribute("aria-describedby") == "name-error"
    assert await field.evaluate(border) != before

    await field.fill("Ada")
    await page.get_by_role("button", name="Say hello").click()
    await page.get_by_role("status").get_by_text("Hello Ada!").wait_for()


@pytest.mark.e2e
async def test_link_buttons_and_the_apps_own_classes(
    ssr_app: str, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    await page.goto(ssr_app)
    await page.add_style_tag(content=".plain { background: rgb(1, 2, 3); display: inline; }")
    await page.locator("main").evaluate("(main, html) => { main.innerHTML = html; }", _LINKS)

    style = "(node, name) => getComputedStyle(node)[name]"
    link = page.locator("#link")
    submit = page.locator("#submit")
    for name in ("color", "backgroundColor"):
        assert await link.evaluate(style, name) == await submit.evaluate(style, name)
    plain = page.locator("#plain")
    await plain.hover()
    assert await plain.evaluate(style, "backgroundColor") == "rgb(1, 2, 3)"
    assert await page.locator("#label").evaluate(style, "display") == "inline"


@pytest.mark.e2e
async def test_the_accent_of_a_brand_reaches_the_button(
    ssr_app: str, browser_page: BrowserPage
) -> None:
    page, _, _ = browser_page
    await page.goto(ssr_app)
    button = page.get_by_role("button", name="Say hello")
    assert await button.evaluate(BUTTON_WITH_ANOTHER_ACCENT) == "rgb(153, 0, 0)"


async def _covers_nothing_for_good(page: Any, message: Any) -> None:
    """The message is clear of the header, and of the end of the page once that is in sight."""
    header = await page.get_by_role("banner").bounding_box()
    await page.evaluate("scrollTo(0, document.body.scrollHeight)")
    box = await message.bounding_box()
    assert box["y"] >= header["y"] + header["height"]
    last = page.get_by_role("main").locator("a:visible, button:visible, p:visible").last
    end = await last.bounding_box()
    assert end["y"] + end["height"] <= box["y"]


async def _installable(page: Any) -> None:
    """The page's worker is in charge, and the browser would offer to install the app."""
    await page.evaluate("navigator.serviceWorker.ready")
    await page.wait_for_function("navigator.serviceWorker.controller !== null")
    devtools = await page.context.new_cdp_session(page)
    assert (await devtools.send("Page.getAppManifest"))["errors"] == []
    problems = (await devtools.send("Page.getInstallabilityErrors"))["installabilityErrors"]
    assert [p for p in problems if p["errorId"] != "in-incognito"] == []


@pytest.mark.e2e
@pytest.mark.parametrize("ssr", [False, True], ids=["react", "ssr"])
async def test_the_navigation_of_a_user_fits_the_screen(
    tmp_path: Path, browser_page: BrowserPage, ssr: bool
) -> None:
    name = "internationaloperationsportal"  # longer than a small phone has room for
    target = scaffold_app(name, dest_dir=tmp_path, ssr=ssr, auth=True, teams=True)
    if not ssr:
        await asyncio.to_thread(_build_react, target)
    await asyncio.to_thread(_run, target, sys.executable, "main.py", "migrate")
    page, _, page_errors = browser_page
    bar = page.get_by_role("navigation", name="Main")
    main = page.get_by_role("main")

    async with _served(target) as (url, output):
        await _signed_up(page, url, output)
        current = bar.locator("[aria-current=page]")
        assert (await current.inner_text()).strip() == "Home"
        for width, height in ((320, 640), (390, 844)):  # a bar at the end of the screen
            touch = ("nav a", 'header button:has-text("Log out")')
            await assert_mobile_first(page, width=width, height=height, touch_selectors=touch)
            box = await bar.bounding_box()
            assert (box["x"], box["width"]) == (0, width)
            assert box["y"] + box["height"] == height
            await page.evaluate("scrollTo(0, document.body.scrollHeight)")
            last = await main.locator("code").last.bounding_box()
            assert last["y"] + last["height"] <= box["y"]
        await page.set_viewport_size({"width": 320, "height": 480})
        make_team = main.get_by_role("link", name="Make a team")
        await page.evaluate("scrollTo(0, 0)")
        await bar.get_by_role("link").last.focus()
        for _ in range(3):  # past "Log out", which is after the links
            if await make_team.evaluate("e => e === document.activeElement"):
                break
            await page.keyboard.press("Tab")
        focused, low = await make_team.bounding_box(), await bar.bounding_box()
        assert await make_team.evaluate("e => e === document.activeElement")
        assert focused["y"] + focused["height"] <= low["y"]
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.evaluate("navigator.serviceWorker.ready")
        await page.context.set_offline(True)
        offline = page.get_by_text("You are offline.", exact=True)
        await offline.wait_for()
        message = await offline.bounding_box()
        assert message["y"] + message["height"] <= box["y"]
        await page.context.set_offline(False)
        for width, height, side in ((820, 1180, 92), (1280, 800, 248)):  # a rail, a sidebar
            await assert_mobile_first(page, width=width, height=height)
            box = await bar.bounding_box()
            assert box["x"] + box["width"] <= side
            assert (await main.bounding_box())["x"] >= side
        await page.set_viewport_size({"width": 844, "height": 390})
        await under_a_notch(page, left=47, right=47)
        for part in (current, page.get_by_role("button", name="Log out"), bar):
            assert (await part.bounding_box())["x"] >= 47
        cards = await main.locator("code").last.bounding_box()
        assert cards["x"] + cards["width"] <= 844 - 47
        await under_a_notch(page)
        await bar.get_by_role("link", name="Teams").click()
        await page.wait_for_url("**/teams")
        await assert_error_page(page, f"{url}/missing")
        assert name in await page.locator("header").inner_text()
    assert not page_errors


@pytest.mark.e2e
@pytest.mark.parametrize("ssr", [False, True], ids=["react", "ssr"])
async def test_a_new_app_is_installable_and_keeps_no_signed_in_page(
    tmp_path: Path, browser_page: BrowserPage, ssr: bool
) -> None:
    target = scaffold_app("clinic", dest_dir=tmp_path, ssr=ssr, auth=True)
    if not ssr:
        await asyncio.to_thread(_build_react, target)
    await asyncio.to_thread(_run, target, sys.executable, "main.py", "migrate")
    page, console_errors, page_errors = browser_page
    await page.set_viewport_size({"width": 390, "height": 844})
    install = page.get_by_role("button", name="Install app")
    offline = page.get_by_text("You are offline.", exact=True)
    offline_page = page.get_by_role("heading", name="You are offline", exact=True)

    async def press(button: str) -> None:
        await page.get_by_role("main").get_by_role("button", name=button, exact=True).click()

    def only_the_network_failed() -> None:
        """Errors that a lost connection explains, which are then forgotten."""
        assert all("ERR_INTERNET_DISCONNECTED" in e or "ERR_FAILED" in e for e in console_errors)
        assert all(e.startswith("Network error") for e in page_errors)
        console_errors.clear()
        page_errors.clear()

    async def without_a_connection(path: str) -> None:
        assert console_errors == page_errors == []
        await page.context.set_offline(True)
        await page.goto(url + path)
        await offline_page.wait_for()
        await page.context.set_offline(False)
        only_the_network_failed()
        await page.goto(url + path)

    async with _served(target) as (url, output):
        await page.goto(url)
        await _installable(page)
        assert await install.count() == 0 or await install.is_hidden()
        await page.evaluate(_OFFER_TO_INSTALL)
        await install.click()
        assert await page.evaluate("window.asked")
        await install.wait_for(state="hidden")

        await page.get_by_role("link", name="Sign up").click()
        for label, value in (
            ("Name", "Ada"),
            ("Email", "ada@example.com"),
            ("Password", "correct horse"),
            ("Password again", "correct horse"),
        ):
            await page.get_by_label(label, exact=True).fill(value)
        await press("Sign up")
        await page.get_by_role("heading", name="Check your mail").wait_for()
        await page.goto(await _mailed_link(output, "/verify-email/"))
        await page.get_by_role("heading", name="Hello, Ada").wait_for()
        await page.goto(f"{url}/dashboard")
        assert "/dashboard" not in await page.evaluate(_STORED)
        assert await offline.is_hidden()
        await page.set_viewport_size({"width": 390, "height": 300})  # so that the page scrolls
        await page.context.set_offline(True)
        await offline.wait_for()
        await _covers_nothing_for_good(page, offline)
        await page.context.set_offline(False)
        await page.set_viewport_size({"width": 390, "height": 844})

        if not ssr:  # a visit inside the page gets no answer, and the page stays
            await page.context.set_offline(True)
            await offline.wait_for()
            await page.get_by_role("banner").get_by_role("link").first.click()
            await page.get_by_text("The server could not be reached.").wait_for()
            assert await page.get_by_role("heading", name="Hello, Ada").is_visible()
            await page.context.set_offline(False)
            await offline.wait_for(state="hidden")
            only_the_network_failed()  # Inertia also throws what it could not send

        await without_a_connection("/dashboard")
        await page.get_by_role("heading", name="Hello, Ada").wait_for()
        await page.get_by_role("button", name="Log out").click()
        await page.get_by_role("link", name="Log in").click()
        await page.get_by_role("button", name="Log in", exact=True).wait_for()
        names = "Array.from(document.querySelectorAll('main input'), (input) => input.name)"
        assert {"email", "password", "remember"} <= set(await page.evaluate(names))
        await without_a_connection("/dashboard")
        stored = await page.evaluate(_STORED)
        assert any(path.startswith("/build/") for path in stored) is not ssr
        assert "/dashboard" not in stored
    assert console_errors == page_errors == []


@pytest.mark.e2e
async def test_an_iphone_is_told_how_to_install_a_new_app(
    ssr_app: str, browser_page: BrowserPage
) -> None:
    page, _, page_errors = browser_page
    help_text = page.get_by_text("open the share menu")
    dismiss = page.get_by_role("button", name="Dismiss")
    await page.goto(ssr_app)
    assert await help_text.is_hidden()
    # Only Safari on iPhone and iPad has this.
    await page.add_init_script(
        "Object.defineProperty(Navigator.prototype, 'standalone', {get: () => false})"
    )
    await page.reload()
    await help_text.wait_for()
    await dismiss.click()
    await help_text.wait_for(state="hidden")
    await page.reload()
    await page.wait_for_function("window.karuPwa?.state.installByHand === false")
    assert await help_text.is_hidden()
    assert not page_errors


_TIMES_PAGE = """import { DateTime } from "../../components/DateTime";
import { TextField } from "../../components/TextField";

export default function Index() {
  return (
    <main>
      <p id="starts">
        <DateTime value="2027-05-01T07:00:00+00:00" />
      </p>
      <p id="day">
        <DateTime value="2027-05-01" />
      </p>
      <TextField label="Starts" type="datetime-local" />
    </main>
  );
}
"""


@pytest.mark.e2e
async def test_a_react_app_shows_times_in_its_zone_and_names_it(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    target = scaffold_app("clinic", dest_dir=tmp_path, auth=True)
    (target / "resources/js/pages/Dashboard/Index.tsx").write_text(_TIMES_PAGE, encoding="utf-8")
    bootstrap_path = target / "app/bootstrap.py"
    bootstrap_src = bootstrap_path.read_text(encoding="utf-8")
    updated = bootstrap_src.replace(
        'name="clinic"',
        'name="clinic", timezone="Europe/Vienna"',
        1,
    )
    assert 'timezone="Europe/Vienna"' in updated
    bootstrap_path.write_text(updated, encoding="utf-8")
    await asyncio.to_thread(_build_react, target)
    await asyncio.to_thread(_run, target, sys.executable, "main.py", "migrate")
    page, _, page_errors = browser_page
    device = await page.context.new_cdp_session(page)
    await device.send("Emulation.setTimezoneOverride", {"timezoneId": "America/New_York"})

    async with _served(target) as (url, output):
        await _signed_up(page, url, output)
        assert await page.locator("#starts").inner_text() == "May 1, 2027, 9:00 AM GMT+2"
        assert await page.locator("#day").inner_text() == "May 1, 2027"
        field = page.get_by_label("Starts")
        await page.get_by_text("Time in Europe/Vienna").wait_for()
        assert await field.get_attribute("aria-describedby")
    assert not page_errors


async def _signed_up(page: Any, url: str, output: Path) -> None:
    """Sign up and follow the mailed link, which ends on the dashboard."""
    await page.goto(f"{url}/register")
    for label, value in (
        ("Name", "Ada"),
        ("Email", "ada@example.com"),
        ("Password", "correct horse"),
        ("Password again", "correct horse"),
    ):
        await page.get_by_label(label, exact=True).fill(value)
    await page.get_by_role("main").get_by_role("button", name="Sign up", exact=True).click()
    await page.get_by_role("heading", name="Check your mail").wait_for()
    await page.goto(await _mailed_link(output, "/verify-email/"))
    await page.wait_for_url("**/dashboard")


_KEPT_PAGE = """import { KeptNotice } from "../../components/KeptNotice";
import { AccountMenu } from "../../components/AccountMenu";
import { TextField } from "../../components/TextField";
import { useKeptForm } from "../../hooks/useKeptForm";

export default function Index() {
  const form = useKeptForm("note", {
    title: "", password: "", recovery_code: "hidden-code", account: { pin: "" }, tags: ["a"],
  });
  return (
    <form onSubmit={(e) => { e.preventDefault(); form.post("/dashboard"); }}>
      <AccountMenu />
      <KeptNotice show={form.restored} />
      <TextField label="Title" value={form.data.title}
        onChange={(e) => form.setData("title", e.target.value)} />
      <TextField label="Secret word" type="password" value={form.data.password}
        onChange={(e) => form.setData("password", e.target.value)} />
      <button type="submit">Send</button>
    </form>
  );
}
"""


@pytest.mark.e2e
async def test_a_react_form_keeps_its_text_over_an_expired_session(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    target = scaffold_app("clinic", dest_dir=tmp_path, auth=True)
    (target / "resources/js/pages/Dashboard/Index.tsx").write_text(_KEPT_PAGE, encoding="utf-8")
    routes = target / "app" / "routes" / "web.py"
    routes.write_text(
        routes.read_text(encoding="utf-8").replace(
            """    router.get("/dashboard", dashboard.index).name("dashboard")
""",
            """    router.get("/dashboard", dashboard.index).name("dashboard")
    router.post("/dashboard", dashboard.index)
""",
        ),
        encoding="utf-8",
    )
    await asyncio.to_thread(_build_react, target)
    await asyncio.to_thread(_run, target, sys.executable, "main.py", "migrate")
    page, _, page_errors = browser_page
    title = page.get_by_label("Title")
    notice = page.get_by_text("We kept what you typed.")

    async def log_in() -> None:
        await page.get_by_label("Email", exact=True).fill("ada@example.com")
        await page.get_by_label("Password", exact=True).fill("correct horse")
        await page.get_by_role("main").get_by_role("button", name="Log in").click()
        await title.wait_for()

    async with _served(target) as (url, output):
        await _signed_up(page, url, output)
        await title.fill("Yoga at nine")
        await page.get_by_label("Secret word").fill("hunter2")
        await page.context.clear_cookies()
        await page.get_by_role("button", name="Send").click()
        await page.get_by_role("heading", name="Welcome back").wait_for()
        stored = await page.evaluate("JSON.stringify(sessionStorage)")
        assert "Yoga at nine" in stored
        assert "hunter2" not in stored and "hidden-code" not in stored
        await log_in()
        await notice.wait_for()
        assert await title.input_value() == "Yoga at nine"
        assert await page.get_by_label("Secret word").input_value() == ""

        # Once it has arrived, nothing is kept.
        await page.get_by_role("button", name="Send").click()
        kept = "Object.keys(sessionStorage).some((key) => key.startsWith('karu:form:'))"
        await page.wait_for_function(f"!{kept}")
        await notice.wait_for(state="hidden")
        await page.reload()
        await title.wait_for()
        assert await title.input_value() == ""
        assert not await notice.is_visible()

        # Logging out with something typed keeps nothing.
        await title.fill("Not sent")
        await page.get_by_role("button", name="Log out").click()
        await page.get_by_role("link", name="Log in").wait_for()
        assert not await page.evaluate(kept)
    assert not page_errors


_FOCUSED = "`${document.activeElement.tagName} ${document.activeElement.textContent.trim()}`"


@pytest.mark.e2e
async def test_a_react_app_keeps_the_keyboard_focus(
    tmp_path: Path, browser_page: BrowserPage
) -> None:
    target = scaffold_app("clinic", dest_dir=tmp_path, auth=True)
    await asyncio.to_thread(_build_react, target)
    await asyncio.to_thread(_run, target, sys.executable, "main.py", "migrate")
    page, _, page_errors = browser_page

    async def focused(expected: str) -> None:
        await page.wait_for_function(f"{_FOCUSED} === {expected!r}")

    async with _served(target) as (url, _output):
        await page.goto(f"{url}/login")
        await page.keyboard.press("Tab")
        await focused("BUTTON Skip to the content")
        await page.keyboard.press("Enter")
        await page.wait_for_function("document.activeElement.tagName === 'MAIN'")

        # The button is disabled while it sends, and has the focus again after the answer.
        await page.get_by_label("Email", exact=True).fill("ada@example.com")
        await page.get_by_label("Password", exact=True).fill("wrong")
        button = page.get_by_role("main").get_by_role("button", name="Log in")
        await button.focus()
        await page.keyboard.press("Enter")
        await page.get_by_role("alert").get_by_text("These credentials").wait_for()
        await focused("BUTTON Log in")

        # A link that the next page doesn't have hands the focus to its heading.
        await page.get_by_role("link", name="Forgot your password?").focus()
        await page.keyboard.press("Enter")
        await focused("H1 Forgot your password?")
    assert not page_errors


def _follow_the_theme_guide(target: Path, style_sheet: str) -> None:
    """Steps 1 and 2 of `custom-theme.md`, with another panel and a drawing of your own."""
    guide = read_doc("custom-theme.md")
    theme, brand, *_ = re.findall(r"^```python\n(.*?)^```", guide, re.DOTALL | re.MULTILINE)
    (target / "app" / "theme.py").write_text(theme, encoding="utf-8")
    bootstrap = target / "app" / "bootstrap.py"
    source = bootstrap.read_text(encoding="utf-8")
    source = source.replace("\ndef create_options(", f"\n{brand}\n\ndef create_options(")
    source = source.replace("        env=env,\n", "        env=env,\n        brand=_brand,\n")
    bootstrap.write_text(source, encoding="utf-8")
    panel, _none, drawing = re.findall(r"^```css\n(:root.*?)^```", guide, re.DOTALL | re.MULTILINE)
    picture = target / "public/images/pattern.svg"
    if style_sheet.startswith("resources/"):  # Vite takes the picture from there
        picture = target / "resources/images/pattern.svg"
        drawing = drawing.replace("/static/", "../")
    picture.parent.mkdir(exist_ok=True)
    picture.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"/>', "utf-8")
    with (target / style_sheet).open("a", encoding="utf-8") as sheet:
        sheet.write(f"\n{panel}\n{drawing}")
    _run(target, sys.executable, "-m", "pytest", "-q", "tests/test_standards.py")


@pytest.mark.e2e
@pytest.mark.parametrize("ssr", [False, True], ids=["react", "ssr"])
async def test_a_theme_of_your_own_as_in_the_guide(
    tmp_path: Path, browser_page: BrowserPage, ssr: bool
) -> None:
    target = scaffold_app("clinic", dest_dir=tmp_path, ssr=ssr)
    _follow_the_theme_guide(target, "public/css/app.css" if ssr else "resources/css/app.css")
    if not ssr:
        await asyncio.to_thread(_build_react, target)
    await asyncio.to_thread(_run, target, sys.executable, "main.py", "migrate")
    page, _, page_errors = browser_page
    button = page.get_by_role("button", name="Say hello")
    banner = page.get_by_role("banner")
    async with _served(target) as (url, _output):
        for mode, accent, panel, text in (
            ("light", "#7a2e8a", "#f2ebf4", "#23162a"),
            ("dark", "#dba6e8", "#2a212e", "#f3ecf5"),
        ):
            await page.emulate_media(color_scheme=mode)
            await page.goto(url)
            assert await button.evaluate(HEX_COLORS, ["backgroundColor"]) == [accent]
            assert await banner.evaluate(HEX_COLORS, ["backgroundColor", "color"]) == [panel, text]
        drawing = await banner.evaluate(
            """async e => {
                const value = getComputedStyle(e).getPropertyValue('--karu-kolam');
                const sheet = [...document.styleSheets].find(s => s.href?.includes('app')).href;
                const address = value.match(/url\\(["']?(.*?)["']?\\)$/)[1];
                const found = await fetch(new URL(address, sheet));
                return [value, found.status];
            }"""
        )
        assert "kolam.svg" not in drawing[0]
        assert drawing[1] == 200
    assert not page_errors
