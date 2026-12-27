"""Real-browser Playwright E2E tests against the Karu starter app and Reverb WebSocket hub."""

from __future__ import annotations

import asyncio
import dataclasses
import shutil
import signal
import subprocess
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from browser_helpers import BUTTON_WITH_ANOTHER_ACCENT, is_ci, launch_chromium, under_a_notch
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import FunctionModel

from app.bootstrap import STARTER_ROOT, create_options
from app.models import Note, User
from app.routes import api, web
from karu import App, Routes, broadcast, db, inertia
from karu.auth import Authenticate
from karu.config import Config, Env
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


def _require_starter_build(root: Path = STARTER_ROOT) -> None:
    manifest = root / "public" / "build" / "manifest.json"
    if not manifest.is_file():
        msg = f"Starter frontend build missing ({manifest}); run `pnpm --dir starter run build`."
        if is_ci():
            pytest.fail(msg)
        pytest.skip(msg)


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
    prev_configure = base_opts.configure

    def _configure(cfg: Config, env_: Env) -> Config:
        updated = prev_configure(cfg, env_) if prev_configure is not None else None
        base = updated if updated is not None else cfg
        return dataclasses.replace(
            base,
            app=dataclasses.replace(base.app, name="Karu E2E Starter"),
        )

    def _web_with_ws(router: Router, cfg: Any) -> None:
        async def ws_endpoint(ws: WebSocket) -> None:
            await reverb_serve(ws)

        router.websocket("/ws", ws_endpoint)
        router.middleware(EncryptCookies(), StartSession(), ValidateCSRFToken()).group(_live_routes)
        web.register(router, cfg)

    opts = dataclasses.replace(
        base_opts,
        routes=Routes(web=_web_with_ws, api=api.register),
        configure=_configure,
    )

    sigint_before = signal.getsignal(signal.SIGINT)
    async with live_server(opts) as server:
        assert signal.getsignal(signal.SIGINT) == sigint_before
        await server.app.migrator().run()
        yield server.url, server.app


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
        if is_ci():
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
async def test_a_form_says_when_the_server_cannot_be_reached(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, _app = starter_server
    page, _console_errors, _page_errors = browser_page
    await page.goto(f"{base_url}/notes", wait_until="networkidle")
    alert = page.get_by_role("alert").get_by_text("The server could not be reached.")
    await page.evaluate("window.karuPwa = undefined")  # as in an app without a service worker
    await page.locator("#note-title").fill("Typed while offline")
    await page.context.set_offline(True)
    await page.get_by_role("button", name="Save note").click()
    await alert.wait_for()
    assert await page.locator("#note-title").input_value() == "Typed while offline"

    await page.context.set_offline(False)
    await page.get_by_role("button", name="Save note").click()
    await page.get_by_role("heading", name="Typed while offline").wait_for()
    assert await alert.count() == 0

    await page.context.set_offline(True)
    await page.get_by_role("button", name="Save note").click()
    await alert.wait_for()
    await page.context.set_offline(False)
    # Like a poll, a visit in the background that gets an answer shows that the server is back.
    await page.evaluate(
        "document.dispatchEvent(new CustomEvent('inertia:success', { detail: {} }))"
    )
    await alert.wait_for(state="detached")


@pytest.mark.e2e
async def test_the_install_tip_of_an_iphone_can_be_closed(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, _app = starter_server
    page, _console_errors, page_errors = browser_page
    await page.add_init_script(
        "Object.defineProperty(Navigator.prototype, 'standalone', {get: () => false})"
    )
    await page.goto(base_url)
    tip = page.get_by_text("open the share menu")
    await tip.wait_for()
    await page.get_by_role("button", name="Dismiss").click()
    await tip.wait_for(state="detached")
    await page.reload()
    await page.wait_for_function("window.karuPwa?.state.installByHand === false")
    assert await tip.count() == 0
    assert not page_errors


@pytest.mark.e2e
async def test_a_note_waits_for_a_connection(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, app = starter_server
    page, _console_errors, page_errors = browser_page
    await page.goto(f"{base_url}/notes", wait_until="networkidle")
    await page.wait_for_function("navigator.serviceWorker.controller !== null")
    save = page.get_by_role("button", name="Save note")
    waiting = page.get_by_text("Saved on this device.")  # the notice of Karu

    # The note arrives, but its answer doesn't. It is sent again, and saved once.
    await page.evaluate("""() => {
      const send = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.send = function (body) {
        XMLHttpRequest.prototype.send = send;
        const { onerror } = this;
        this.onload = () => onerror.call(this);
        return send.call(this, body);
      };
    }""")
    await page.locator("#note-title").fill("Arrived")
    await save.click()
    await page.get_by_role("heading", name="Arrived").wait_for()
    await waiting.wait_for(state="detached")
    assert await page.locator("#note-title").input_value() == ""

    await page.context.set_offline(True)
    await page.locator("#note-title").fill("Typed while offline")
    await save.click()
    await waiting.wait_for()
    assert await page.locator("#note-title").input_value() == ""
    assert await page.get_by_text("The server could not be reached.").count() == 0
    await page.context.set_offline(False)
    await page.get_by_role("heading", name="Typed while offline").wait_for()
    await waiting.wait_for(state="detached")

    await page.context.set_offline(True)
    await page.locator("#note-title").fill(" ")
    await page.locator("#note-body").fill("Without a title")
    await save.click()
    await waiting.wait_for()
    await page.context.set_offline(False)
    await page.get_by_role("button", name="Correct it").click()
    await page.get_by_text("Title is required.").wait_for()
    assert await page.locator("#note-body").input_value() == "Without a title"
    await page.locator("#note-title").fill("Corrected")
    await save.click()
    await page.get_by_role("heading", name="Corrected").wait_for()

    async with app.db.session(read_only=True) as session:
        titles = (await session.scalars(sa.select(Note.title).order_by(Note.id))).all()
    assert list(titles) == ["Arrived", "Typed while offline", "Corrected"]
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
        await launch_chromium(_FakePW(RuntimeError("Executable doesn't exist")))

    # Outside CI, missing executable skips cleanly, while unexpected crashes still raise.
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(pytest.skip.Exception, match="Playwright Chromium executable not installed"):
        await launch_chromium(_FakePW(RuntimeError("Executable doesn't exist")))
    with pytest.raises(RuntimeError, match="sandbox crashed"):
        await launch_chromium(_FakePW(RuntimeError("sandbox crashed")))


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


@pytest.mark.e2e
async def test_an_error_is_shown_at_its_field(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, _app = starter_server
    page, _console_errors, _page_errors = browser_page

    await page.goto(f"{base_url}/notes")
    await page.locator("#note-body").fill("Text I don't want to lose")
    await page.get_by_role("button", name="Save note").click()

    title = page.locator("#note-title[aria-invalid=true]")
    await title.wait_for()
    error = page.locator("#" + await title.get_attribute("aria-describedby"))
    assert await error.inner_text()
    border = await title.evaluate("e => getComputedStyle(e).borderTopColor")
    assert border == await error.evaluate("e => getComputedStyle(e).color")
    assert border != await page.locator("#note-body").evaluate(
        "e => getComputedStyle(e).borderTopColor"
    )
    assert await page.locator("#note-body").input_value() == "Text I don't want to lose"


# The markup of the login page in the "Build Login" guide.
_PLAIN_FORM = """
<main>
  <h1>Log in</h1>
  <p role="status">Your password is changed.</p>
  <form>
    <label>Email <input type="email" aria-invalid="true" aria-describedby="email-error"></label>
    <p id="email-error" role="alert">Wrong address or password.</p>
    <label>Password <input type="password"></label>
    <label><input type="checkbox"> Remember me</label>
    <button>Log in</button>
    <input type="submit" value="Send">
    <button class="p-1">Own look</button>
  </form>
  <a href="/a">Forgot your password?</a><a href="/b">Sign up</a>
</main>
"""


@pytest.mark.e2e
async def test_a_plain_form_is_usable_without_classes(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, _app = starter_server
    page, _console_errors, _page_errors = browser_page
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto(base_url)
    await page.get_by_role("heading", name="Karu").wait_for()
    await page.evaluate("html => { document.body.innerHTML = html }", _PLAIN_FORM)

    async def style(selector: str, name: str) -> str:
        return await page.locator(selector).evaluate("(e, name) => getComputedStyle(e)[name]", name)

    field = await page.locator("input[type=password]").bounding_box()
    assert field["x"] >= 16
    assert field["x"] + field["width"] <= 390 - 16
    assert field["height"] >= 44
    assert await style("input[type=password]", "borderTopWidth") == "1px"
    assert await style("input[type=password]", "fontSize") == "16px"
    assert await style("input[type=email]", "borderTopColor") == await style(
        "#email-error", "color"
    )

    checkbox = await page.locator("input[type=checkbox]").bounding_box()
    assert checkbox["width"] < 24

    button = "button:not([class])"
    assert (await page.locator(button).bounding_box())["height"] >= 44
    assert await style(button, "backgroundColor") != "rgba(0, 0, 0, 0)"
    for name in ("backgroundColor", "color", "minHeight"):
        assert await style("input[type=submit]", name) == await style(button, name)
    assert await style("button.p-1", "backgroundColor") == "rgba(0, 0, 0, 0)"
    assert await style("main [role=status]", "backgroundColor") != "rgba(0, 0, 0, 0)"

    first = await page.locator("main > a").first.bounding_box()
    second = await page.locator("main > a").last.bounding_box()
    assert second["x"] >= first["x"] + first["width"] + 8 or second["y"] > first["y"]


@pytest.mark.e2e
@pytest.mark.parametrize("path", ["/notes", "/nothing-here"])
async def test_the_accent_of_a_brand_reaches_the_page(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
    path: str,
) -> None:
    base_url, _app = starter_server
    page, _console_errors, _page_errors = browser_page
    await page.goto(base_url + path, wait_until="networkidle")
    button = page.locator("main .bg-accent, main button").last
    assert await button.evaluate(BUTTON_WITH_ANOTHER_ACCENT) == "rgb(153, 0, 0)"


@pytest.mark.e2e
async def test_the_notes_and_their_message_fit_an_installed_app(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, _app = starter_server
    page, _console_errors, page_errors = browser_page
    await page.set_viewport_size({"width": 320, "height": 640})
    await under_a_notch(page, top=47, bottom=34)
    await page.goto(f"{base_url}/notes", wait_until="networkidle")
    back = page.get_by_role("link", name="Back to Welcome")
    assert (await back.bounding_box())["y"] >= 47

    await page.locator("#note-title").fill("a" * 80)
    await page.locator("#note-body").fill("b" * 120)
    await page.get_by_role("button", name="Save note").click()
    message = page.get_by_role("status")
    await message.wait_for()
    assert await page.evaluate("document.documentElement.scrollWidth") == 320
    box = await message.bounding_box()
    assert box["y"] + box["height"] <= 640 - 34
    dismiss = await message.get_by_role("button").bounding_box()
    assert dismiss["width"] >= 44
    assert dismiss["height"] >= 44
    assert not page_errors


@pytest.mark.e2e
async def test_a_phone_on_its_side_does_not_zoom_into_the_language(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, _app = starter_server
    browser = browser_page[0].context.browser
    context = await browser.new_context(
        viewport={"width": 844, "height": 390}, has_touch=True, is_mobile=True
    )
    try:
        page = await context.new_page()
        await page.goto(base_url, wait_until="networkidle")
        language = page.get_by_label("Language")
        assert await language.evaluate("e => getComputedStyle(e).fontSize") == "16px"
        assert (await language.bounding_box())["height"] >= 44
    finally:
        await context.close()
