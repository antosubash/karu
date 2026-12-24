"""Real-browser Playwright E2E tests against the Karu starter app and Reverb WebSocket hub."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import os
import signal
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest

from app.bootstrap import STARTER_ROOT, create_options
from app.models import Note
from app.routes import api, web
from karu import App, Routes, broadcast, inertia, model
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.inertia import broadcast_live, live
from karu.reverb import serve as reverb_serve
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.testing import live_server
from karu.web import Request, Response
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


async def _live_notes(request: Request) -> Response:
    """The starter's Notes page, with ``notes`` as a live prop on the channel in the URL."""

    async def titles() -> list[dict[str, Any]]:
        return [
            {"id": n.id, "title": n.title, "body": n.body} for n in await model.query(Note).get()
        ]

    notes = live(request.path_params["channel"], titles, throttle_ms=0)
    return await inertia.render("Notes", {"notes": notes}, request=request)


def _live_routes(router: Router) -> None:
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


async def _add_note_and_broadcast(app: App, title: str, channel: str) -> None:
    async with app.scope():
        await model.create(Note, {"title": title, "body": None})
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
        await model.create(Note, {"title": "Added while offline", "body": None})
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

    assert await page.evaluate("window.__karuSpaSentinel") == "intact"
    assert console_errors == []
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
