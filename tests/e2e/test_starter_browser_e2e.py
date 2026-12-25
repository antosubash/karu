"""Real-browser Playwright E2E tests against the Karu starter app and Reverb WebSocket hub."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import os
import shutil
import signal
import subprocess
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import FunctionModel

from app.bootstrap import STARTER_ROOT, create_options
from app.models import Note, User
from app.routes import api, web
from karu import App, Routes, broadcast, db, inertia
from karu.auth import Authenticate
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.inertia import broadcast_live, live
from karu.inertia.ssr import SSRClient
from karu.reverb import serve as reverb_serve
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.testing import fake_ai, live_server
from karu.testing.contracts._helpers import FrameRecorder
from karu.web import Request, Response, redirect
from karu.web.websocket import WebSocket


def _is_ci() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def _require_starter_build(root: Path = STARTER_ROOT) -> None:
    manifest = root / "public" / "build" / "manifest.json"
    if not manifest.is_file():
        msg = f"Starter frontend build missing ({manifest}); run `pnpm --dir starter run build`."
        if _is_ci():
            pytest.fail(msg)
        pytest.skip(msg)


def _is_missing_browser_error(exc: Exception) -> bool:
    lowered = str(exc).lower()
    return (
        "executable doesn't exist" in lowered
        or "please run the following command" in lowered
        or "cannot find" in lowered
    )


async def _launch_chromium(pw: Any) -> Any:
    """Launch headless Chromium, falling back to system Chrome or skipping locally if absent."""
    try:
        return await pw.chromium.launch(headless=True)
    except Exception as bundled_err:
        try:
            return await pw.chromium.launch(headless=True, channel="chrome")
        except Exception:
            if _is_ci() or not _is_missing_browser_error(bundled_err):
                raise bundled_err from None
            first_line = str(bundled_err).splitlines()[0] if str(bundled_err) else str(bundled_err)
            pytest.skip(f"Playwright Chromium executable not installed: {first_line}")


def _import_playwright_async() -> Any:
    try:
        return importlib.import_module("playwright.async_api")
    except ImportError as exc:
        if _is_ci():
            pytest.fail(f"playwright.async_api is required in CI: {exc}")
        pytest.skip(f"playwright not installed: {exc}")


async def _add_note(title: str) -> None:
    async with db.session() as session:
        session.add(Note(title=title))


async def _live_notes(request: Request) -> Response:
    """The starter's Notes page, with ``notes`` as a live prop on the channel in the URL."""

    async def titles() -> list[dict[str, Any]]:
        async with db.session(read_only=True) as session:
            notes = (await session.scalars(sa.select(Note))).all()
        return [{"id": n.id, "title": n.title, "body": n.body} for n in notes]

    notes = live(request.path_params["channel"], titles, throttle_ms=0)
    return await inertia.render("Notes", {"notes": notes}, request=request)


async def _log_in(request: Request) -> Response:
    async with db.session() as session:
        user = User(name="Ada", email="ada@example.com", password="none")
        session.add(user)
    await request.app.session_guard.login(request, user)
    return redirect("/private-notes", status=303)


async def _log_out(request: Request) -> Response:
    await request.app.session_guard.logout(request)
    return redirect("/", status=303)


async def _private_notes(request: Request) -> Response:
    notes = [{"id": 1, "title": "Private note", "body": ""}]
    return await inertia.render("Notes", {"notes": notes}, request=request)


def _live_routes(router: Router) -> None:
    router.get("/log-in", _log_in)
    router.match(("GET", "POST"), "/log-out", _log_out)
    router.get("/private-notes", _private_notes).middleware(Authenticate(redirect_to="/"))
    broadcast.routes(router)
    router.get("/live-notes/{channel}", _live_notes)


@pytest.fixture
async def starter_server(tmp_path: Path) -> AsyncGenerator[tuple[str, App]]:
    """Boot the starter app + Reverb /ws endpoint on an ephemeral localhost port."""
    _require_starter_build()
    db_path = tmp_path / "starter_e2e.db"
    env = read_testing_env(
        {
            "APP_NAME": "Karu E2E Starter",
            "APP_ENV": "local",
            "APP_DEBUG": "true",
            "APP_KEY": generate_key(),
            "DB_URL": f"sqlite+aiosqlite:///{db_path}",
            "SESSION_SECURE_COOKIE": "false",
            "AI_CONVERSATION_STORE": "database",
        },
        root=STARTER_ROOT,
    )
    base_opts = create_options(env)

    def _web_with_ws(router: Router, cfg: Any) -> None:
        async def ws_endpoint(ws: WebSocket) -> None:
            await reverb_serve(ws)

        router.websocket("/ws", ws_endpoint)
        router.middleware(EncryptCookies(), StartSession(), ValidateCSRFToken()).group(_live_routes)
        web.register(router, cfg)

    opts = dataclasses.replace(
        base_opts,
        routes=Routes(web=_web_with_ws, api=api.register),
    )

    sigint_before = signal.getsignal(signal.SIGINT)
    async with live_server(opts) as server:
        assert signal.getsignal(signal.SIGINT) == sigint_before
        await server.app.migrator().run()
        yield server.url, server.app


@pytest.fixture
async def browser_page() -> AsyncGenerator[tuple[Any, list[str], list[str]]]:
    """Yield a real headless Chromium page along with collected console/page errors."""
    playwright_async = _import_playwright_async()
    async with playwright_async.async_playwright() as pw:
        browser = await _launch_chromium(pw)
        context = await browser.new_context()
        page = await context.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            yield page, console_errors, page_errors
        finally:
            await context.close()
            await browser.close()


@pytest.mark.e2e
async def test_starter_inertia_render_and_spa_navigation(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, _app = starter_server
    page, console_errors, page_errors = browser_page

    await page.goto(base_url, wait_until="networkidle")
    await page.get_by_role("heading", name="Karu").wait_for()
    assert "Karu E2E Starter" in await page.content()

    # Plant a sentinel on window to prove Inertia SPA navigation does not full-reload.
    await page.evaluate("window.__karuSpaSentinel = 'intact'")

    await page.get_by_role("link", name="Notes").click()
    await page.wait_for_url(f"{base_url}/notes")
    await page.get_by_role("heading", name="Notes", exact=True).wait_for()
    assert await page.evaluate("window.__karuSpaSentinel") == "intact"

    await page.get_by_role("link", name="Back to Welcome").click()
    await page.wait_for_url(f"{base_url}/")
    await page.get_by_role("heading", name="Karu").wait_for()
    assert await page.evaluate("window.__karuSpaSentinel") == "intact"

    assert console_errors == []
    assert page_errors == []


def _build_ssr_renderer() -> Path:
    """Build the starter's server-side renderer, which the plain `build` script leaves out."""
    pnpm, node = shutil.which("pnpm"), shutil.which("node")
    if pnpm is None or node is None:
        if _is_ci():
            pytest.fail("pnpm and node are required in CI")
        pytest.skip("pnpm or node not installed")
    subprocess.run(  # noqa: S603
        [pnpm, "exec", "vite", "build", "--ssr", "resources/js/ssr.tsx"],
        cwd=STARTER_ROOT,
        check=True,
        capture_output=True,
    )
    return STARTER_ROOT / "build" / "ssr" / "ssr.js"


@pytest.fixture
async def ssr_renderer() -> AsyncGenerator[str]:
    """Run the starter's SSR server, and yield the URL that renders a page."""
    script = await asyncio.to_thread(_build_ssr_renderer)
    process = await asyncio.create_subprocess_exec(
        "node", str(script), stdout=asyncio.subprocess.PIPE
    )
    try:
        assert process.stdout is not None
        async with asyncio.timeout(20):
            line = b""
            while b"SSR server started" not in line:
                line = await process.stdout.readline()
                assert line, "the SSR server stopped before it started"
        yield "http://127.0.0.1:13714/render"
    finally:
        if process.returncode is None:
            process.terminate()
        await process.wait()


@pytest.mark.e2e
async def test_the_browser_hydrates_the_server_rendered_page(
    ssr_renderer: str,
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, app = starter_server
    page, console_errors, page_errors = browser_page
    app.inertia.ssr_client = SSRClient(ssr_renderer)

    scripts_may_load = asyncio.Event()

    async def hold(route: Any) -> None:
        await scripts_may_load.wait()
        await route.continue_()

    await page.route("**/build/assets/*.js", hold)
    await page.goto(base_url, wait_until="commit")
    await page.wait_for_selector("h1")  # the server's HTML, before any script ran
    await page.evaluate("document.querySelector('h1').dataset.fromServer = 'yes'")
    scripts_may_load.set()
    await page.wait_for_function(
        "Object.keys(document.querySelector('h1')).some((k) => k.startsWith('__reactFiber'))"
    )
    # createRoot would have replaced the node; hydrateRoot keeps it.
    assert await page.evaluate("document.querySelector('h1').dataset.fromServer") == "yes"
    assert console_errors == []
    assert page_errors == []


@pytest.mark.e2e
async def test_starter_notes_csrf_validation_and_flash_round_trip(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, _app = starter_server
    page, console_errors, page_errors = browser_page

    await page.goto(f"{base_url}/notes", wait_until="networkidle")
    await page.get_by_role("heading", name="Notes", exact=True).wait_for()

    cookies = await page.context.cookies()
    cookie_names = {c["name"] for c in cookies}
    assert "XSRF-TOKEN" in cookie_names

    # Submitting blank title triggers server-side validation error via Inertia redirect.
    await page.get_by_role("button", name="Save note").click()
    await page.get_by_text("Title is required.").wait_for()

    # Valid submission persists note, shows flash message, and survives reload.
    await page.locator("#note-title").fill("Playwright E2E Note")
    await page.locator("#note-body").fill("Verified in real Chromium.")
    await page.get_by_role("button", name="Save note").click()

    flash = page.get_by_role("status")
    await flash.wait_for()
    assert "Note saved." in (await flash.inner_text())
    await page.get_by_role("heading", name="Playwright E2E Note").wait_for()
    await page.get_by_text("Verified in real Chromium.").wait_for()

    await page.reload(wait_until="networkidle")
    await page.get_by_role("heading", name="Playwright E2E Note").wait_for()

    assert console_errors == []
    assert page_errors == []


@pytest.mark.e2e
@pytest.mark.parametrize("full_page_load", [False, True])
async def test_back_button_shows_no_private_page_after_logout(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
    full_page_load: bool,
) -> None:
    base_url, _app = starter_server
    page, _console_errors, page_errors = browser_page
    private = page.get_by_role("heading", name="Private note")

    async def go_home() -> None:
        await page.get_by_role("link", name="Back to Welcome").click()
        await page.wait_for_url(f"{base_url}/")
        await page.get_by_role("heading", name="Karu").wait_for()

    await page.goto(f"{base_url}/log-in", wait_until="networkidle")
    await private.wait_for()
    await go_home()
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    await page.go_back()
    await private.wait_for()
    assert not [url for url in requests if "/private-notes" in url]  # it came from the history

    if full_page_load:
        await page.goto(f"{base_url}/log-out", wait_until="networkidle")
    else:  # the form's visit becomes the logout, as a "Log out" button would send it
        await page.route("**/notes", lambda route: route.continue_(url=f"{base_url}/log-out"))
        await page.get_by_role("button", name="Save note").click()
    await page.wait_for_url(f"{base_url}/")
    await page.get_by_role("heading", name="Karu").wait_for()

    async with page.expect_response("**/private-notes"):  # asks the server, which sends it home
        await page.go_back()
    await page.wait_for_url(f"{base_url}/")
    await page.get_by_role("heading", name="Karu").wait_for()
    assert await private.count() == 0
    assert page_errors == []


async def _add_note_and_broadcast(app: App, title: str, channel: str) -> None:
    async with app.scope():
        await _add_note(title)
        await broadcast_live(channel)


@pytest.mark.e2e
@pytest.mark.parametrize("channel", ["notes", "private-notes"])
async def test_live_props_reload_on_broadcast_and_after_a_lost_connection(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
    channel: str,
) -> None:
    base_url, app = starter_server
    page, console_errors, page_errors = browser_page
    app.reverb.authorize("private-notes", lambda _requester: True)

    async def subscribed() -> None:
        async with asyncio.timeout(10):
            while channel not in app.reverb.channels():
                await asyncio.sleep(0.02)

    await page.goto(f"{base_url}/live-notes/{channel}", wait_until="networkidle")
    await subscribed()
    await page.evaluate("window.__karuSpaSentinel = 'intact'")

    await _add_note_and_broadcast(app, "First live note", channel)
    await page.get_by_role("heading", name="First live note").wait_for()

    # Drop the socket, and add a note that no broadcast announces: only the reload that follows
    # the new connection can bring it in.
    async with app.scope():
        await _add_note("Added while offline")
    for conn in list(app.reverb._by_socket.values()):
        await conn.ws.close()
    await page.get_by_role("heading", name="Added while offline").wait_for()

    await subscribed()
    await _add_note_and_broadcast(app, "Second live note", channel)
    await page.get_by_role("heading", name="Second live note").wait_for()

    # Leaving the page closes the socket.
    await page.get_by_role("link", name="Back to Welcome").click()
    await page.wait_for_url(f"{base_url}/")
    async with asyncio.timeout(10):
        while app.reverb.connection_count():
            await asyncio.sleep(0.02)

    # Coming back loads the page once: a socket closed on purpose is not a lost connection.
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    await page.go_back()
    await page.get_by_role("heading", name="Second live note").wait_for()
    await subscribed()
    await page.wait_for_timeout(300)
    assert not [url for url in requests if "/live-notes/" in url]

    assert await page.evaluate("window.__karuSpaSentinel") == "intact"
    assert console_errors == []
    assert page_errors == []


@pytest.mark.e2e
async def test_live_props_retry_when_the_channel_cannot_be_authorized_yet(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, app = starter_server
    page, _console_errors, page_errors = browser_page
    app.reverb.authorize("private-notes", lambda _requester: True)
    answers: list[int] = []

    async def unavailable_once(route: Any) -> None:
        answers.append(1)
        if len(answers) == 2:  # announced by no event that this page could have heard
            async with app.scope():
                await _add_note("Added while waiting")
        await (route.fulfill(status=503) if len(answers) == 1 else route.continue_())

    await page.route("**/broadcasting/auth", unavailable_once)
    await page.goto(f"{base_url}/live-notes/private-notes", wait_until="networkidle")
    async with asyncio.timeout(10):
        while "private-notes" not in app.reverb.channels():
            await asyncio.sleep(0.02)
    assert len(answers) == 2
    await page.get_by_role("heading", name="Added while waiting").wait_for()

    await _add_note_and_broadcast(app, "Heard after a retry", "private-notes")
    await page.get_by_role("heading", name="Heard after a retry").wait_for()
    assert page_errors == []


@pytest.mark.e2e
async def test_a_crowd_spreads_and_merges_its_reloads(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, app = starter_server
    page, _console_errors, page_errors = browser_page
    await page.goto(f"{base_url}/live-notes/notes", wait_until="networkidle")
    async with asyncio.timeout(10):
        while "notes" not in app.reverb.channels():
            await asyncio.sleep(0.02)
    for _ in range(50):
        app.reverb.subscribe("notes", FrameRecorder())
    reloads: list[str] = []
    page.on("request", lambda r: reloads.append(r.url) if "/live-notes/" in r.url else None)
    for n in range(10):
        await _add_note_and_broadcast(app, f"Note {n} of a burst", "notes")
    await page.get_by_role("heading", name="Note 9 of a burst").wait_for()
    assert len(reloads) < 5
    assert page_errors == []


@pytest.mark.e2e
async def test_live_props_reload_when_the_first_connection_fails(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, app = starter_server
    page, _console_errors, page_errors = browser_page
    sockets: list[int] = []

    async def refuse_first(ws: Any) -> None:
        sockets.append(1)
        if len(sockets) == 1:
            async with app.scope():
                await _add_note("Added before connecting")
            await ws.close()
        else:
            ws.connect_to_server()

    await page.route_web_socket("**/ws", refuse_first)
    await page.goto(f"{base_url}/live-notes/notes")
    await page.get_by_role("heading", name="Added before connecting").wait_for()
    assert len(sockets) == 2
    assert page_errors == []


async def test_e2e_guards_fail_in_ci_and_preserve_unexpected_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _BrokenChromium:
        def __init__(self, exc: Exception) -> None:
            self._exc = exc

        async def launch(self, **_kwargs: Any) -> Any:
            raise self._exc

    class _FakePW:
        def __init__(self, exc: Exception) -> None:
            self.chromium = _BrokenChromium(exc)

    # In CI, missing build or missing browser must fail rather than silently skipping.
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match="Starter frontend build missing"):
        _require_starter_build(tmp_path)
    with pytest.raises(RuntimeError, match="Executable doesn't exist"):
        await _launch_chromium(_FakePW(RuntimeError("Executable doesn't exist")))

    # Outside CI, missing executable skips cleanly, while unexpected crashes still raise.
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(pytest.skip.Exception, match="Playwright Chromium executable not installed"):
        await _launch_chromium(_FakePW(RuntimeError("Executable doesn't exist")))
    with pytest.raises(RuntimeError, match="sandbox crashed"):
        await _launch_chromium(_FakePW(RuntimeError("sandbox crashed")))


@pytest.mark.e2e
async def test_starter_language_switcher_translates_and_remembers(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, _app = starter_server
    page, _console_errors, page_errors = browser_page

    await page.goto(base_url, wait_until="networkidle")
    assert await page.evaluate("document.documentElement.lang") == "en"
    await page.get_by_label("Language").select_option("es")
    await page.get_by_label("Idioma").wait_for()
    assert await page.evaluate("document.documentElement.lang") == "es"

    # The choice survives navigation, and covers page text, plurals and server messages.
    await page.get_by_role("link", name="Notas").click()
    await page.get_by_role("heading", name="Notas", exact=True).wait_for()
    await page.get_by_text("0 notas", exact=True).wait_for()
    await page.get_by_role("button", name="Guardar nota").click()
    await page.get_by_text("El título es obligatorio.").wait_for()
    await page.locator("#note-title").fill("Nota de prueba")
    await page.get_by_role("button", name="Guardar nota").click()
    await page.get_by_text("1 nota", exact=True).wait_for()
    assert "Nota guardada." in await page.get_by_role("status").inner_text()
    assert page_errors == []


@pytest.mark.e2e
async def test_starter_chat_streams_stops_and_survives_a_reload(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    async def slowly(messages: list[ModelMessage], info: Any) -> AsyncIterator[str]:
        for i in range(400):
            yield f"word{i} "
            await asyncio.sleep(0.02)

    base_url, app = starter_server
    page, console_errors, page_errors = browser_page
    answers = page.locator("article[data-role=assistant]")

    # Plain HTTP on a local network has no crypto.randomUUID.
    await page.add_init_script("delete Crypto.prototype.randomUUID")
    with fake_ai(app, "You have no notes yet.") as fake:
        await page.goto(f"{base_url}/chat", wait_until="networkidle")
        await page.get_by_label("Message").fill("What do my notes say?")
        await page.get_by_role("button", name="Send").click()
        await page.get_by_text("You have no notes yet.").wait_for()
        await page.get_by_role("button", name="Send").wait_for()
        fake.assert_prompted("assistant", "What do my notes say?", times=1)

    # A message that fails goes back into the input, and nothing of it stays in the chat.
    with fake_ai(app, []):
        await page.get_by_label("Message").fill("Lost?")
        await page.get_by_role("button", name="Send").click()
        await page.get_by_role("alert").wait_for()
        assert await page.get_by_label("Message").input_value() == "Lost?"
        assert await page.locator("article").count() == 2
        await page.get_by_label("Message").fill("")

    # So does one that a redirect to a page swallowed.
    await page.route("**/chat", lambda route: route.fulfill(content_type="text/html", body="Hi"))
    await page.get_by_label("Message").fill("Where to?")
    await page.get_by_role("button", name="Send").click()
    await page.wait_for_function("document.querySelector('#chat-message').value === 'Where to?'")
    assert await page.locator("article").count() == 2
    await page.unroute("**/chat")

    # And one that never reached the server. An answer that was cut off says so.
    await page.route("**/chat", lambda route: route.abort())
    await page.get_by_label("Message").fill("Offline?")
    await page.get_by_role("button", name="Send").click()
    await page.get_by_text("could not be reached").wait_for()
    assert await page.get_by_label("Message").input_value() == "Offline?"
    assert [e for e in console_errors if "ERR_FAILED" not in e] == []
    console_errors.clear()  # the browser logs the request that failed on purpose
    await page.unroute("**/chat")

    cut_off = 'data: {"type":"text-start"}\n\n'  # as when the server restarts
    await page.route(
        "**/chat", lambda route: route.fulfill(content_type="text/event-stream", body=cut_off)
    )
    await page.get_by_role("button", name="Send").click()
    await page.get_by_text("The answer was cut off.").wait_for()
    await page.unroute("**/chat")
    await page.get_by_label("Message").fill("")

    # The browser restores the page as it was first loaded, before the answer.
    await page.get_by_role("link", name="Back to Welcome").click()
    await page.wait_for_url(f"{base_url}/")
    await page.go_back()
    await page.get_by_text("You have no notes yet.").wait_for()

    with fake_ai(app, FunctionModel(stream_function=slowly)):
        await page.get_by_label("Message").fill("Tell me more")
        await page.get_by_role("button", name="Send").click()
        await page.get_by_text("word5 ").wait_for()
        await page.get_by_role("button", name="Stop").click()
        await page.get_by_role("button", name="Send").wait_for()

    # The answer that was stopped is still there after a reload, because the server saved it.
    async with asyncio.timeout(5):
        while True:
            [record] = await app.ai.conversations.read_records()
            entries = await app.ai.conversations.load_entries(record.conversation_id)
            if entries is not None and len(entries) == 4:
                break
            await asyncio.sleep(0.01)
    await page.reload(wait_until="networkidle")
    assert await answers.count() == 2
    stopped = await answers.nth(1).inner_text()
    assert stopped.startswith("word0 word1 ")
    assert "word399" not in stopped

    await page.get_by_role("button", name="New chat").click()
    await page.get_by_text("Ask something about your notes.").wait_for()
    assert console_errors == []
    assert page_errors == []


@pytest.mark.e2e
async def test_expired_csrf_keeps_form_input_and_shows_alert(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, _app = starter_server
    page, console_errors, page_errors = browser_page

    await page.goto(f"{base_url}/notes", wait_until="networkidle")
    await page.get_by_label("Title").fill("Typed before expiry")
    await page.get_by_label("Body").fill("Keep every word of this.")

    # Simulate an expired session by clearing cookies in the browser context before submitting.
    await page.context.clear_cookies()
    await page.get_by_role("button", name="Save note").click()

    alert = page.get_by_role("alert")
    await alert.wait_for()
    assert "CSRF token mismatch" in await alert.inner_text()
    assert await page.get_by_label("Title").input_value() == "Typed before expiry"
    assert await page.get_by_label("Body").input_value() == "Keep every word of this."

    # The 303 redirect refreshed XSRF-TOKEN, so clicking Save note again succeeds immediately.
    await page.get_by_role("button", name="Save note").click()
    await page.get_by_role("heading", name="Typed before expiry").wait_for()
    assert await page.get_by_label("Title").input_value() == ""
    assert await page.get_by_role("alert").count() == 0
    assert console_errors == []
    assert page_errors == []
