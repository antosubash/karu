"""Real-browser Playwright E2E tests against the Karu starter app and Reverb WebSocket hub."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import socket
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from app import routes as starter_routes
from app.bootstrap import STARTER_ROOT, create_options
from app.models import Note
from karu import App, Routes, model
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.inertia import broadcast_live
from karu.reverb import serve as reverb_serve
from karu.routing import Router
from karu.web.websocket import WebSocket

pytestmark = pytest.mark.e2e


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _require_starter_build() -> None:
    manifest = STARTER_ROOT / "public" / "build" / "manifest.json"
    if not manifest.is_file():
        pytest.skip(
            f"Starter frontend build missing ({manifest}); run `pnpm --dir starter run build`."
        )


async def _launch_chromium(pw: Any) -> Any:
    """Launch headless Chromium, falling back to system Chrome or skipping cleanly."""
    try:
        return await pw.chromium.launch(headless=True)
    except Exception as bundled_err:
        try:
            return await pw.chromium.launch(headless=True, channel="chrome")
        except Exception:
            first_line = str(bundled_err).splitlines()[0] if str(bundled_err) else str(bundled_err)
            pytest.skip(f"Playwright Chromium executable not installed: {first_line}")


@pytest.fixture
async def starter_server(tmp_path: Path) -> AsyncGenerator[tuple[str, App]]:
    """Boot the starter app + Reverb /ws endpoint on an ephemeral localhost port."""
    _require_starter_build()
    port = _find_free_port()
    db_path = tmp_path / "starter_e2e.db"
    env = read_testing_env(
        {
            "APP_NAME": "Karu E2E Starter",
            "APP_ENV": "local",
            "APP_DEBUG": "true",
            "APP_URL": f"http://127.0.0.1:{port}",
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
        starter_routes.web(router, cfg)

    opts = dataclasses.replace(
        base_opts,
        routes=Routes(web=_web_with_ws, api=starter_routes.api),
    )
    app = App(opts)
    await app.migrator().run()

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        lifespan="on",
        proxy_headers=False,
    )

    class _NoSignalServer(uvicorn.Server):
        def install_signal_handlers(self) -> None:
            return

    server = _NoSignalServer(config)
    serve_task = asyncio.create_task(server.serve())

    try:
        for _ in range(100):
            if server.started:
                break
            if serve_task.done():
                serve_task.result()
            await asyncio.sleep(0.05)
        assert server.started, "uvicorn failed to start within 5s"
        yield f"http://127.0.0.1:{port}", app
    finally:
        server.should_exit = True
        with contextlib.suppress(Exception):
            await asyncio.wait_for(serve_task, timeout=5.0)
        await app.close()


@pytest.fixture
async def browser_page() -> AsyncGenerator[tuple[Any, list[str], list[str]]]:
    """Yield a real headless Chromium page along with collected console/page errors."""
    playwright_async = pytest.importorskip("playwright.async_api")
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


async def test_starter_reverb_ws_live_event_triggers_client_reload(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    base_url, app = starter_server
    page, console_errors, page_errors = browser_page

    await page.goto(f"{base_url}/notes", wait_until="networkidle")
    await page.get_by_role("heading", name="Notes", exact=True).wait_for()

    # Open a real browser WebSocket to Reverb /ws, subscribe to "notes", and trigger
    # an Inertia partial reload when an `inertia:live` broadcast arrives.
    subscribed = await page.evaluate(
        """async () => {
            window.__liveFrames = [];
            window.__liveReloadedTitles = null;
            const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
            const ws = new WebSocket(`${proto}//${window.location.host}/ws`);
            window.__karuWs = ws;
            return await new Promise((resolve, reject) => {
                const timer = setTimeout(() => reject(new Error('WS subscribe timeout')), 5000);
                ws.addEventListener('message', async (ev) => {
                    const frame = JSON.parse(ev.data);
                    if (frame.event === 'karu:connection_established') {
                        ws.send(JSON.stringify({
                            event: 'karu:subscribe',
                            data: { channel: 'notes' },
                        }));
                    } else if (frame.event === 'karu_internal:subscription_succeeded') {
                        clearTimeout(timer);
                        resolve(frame.channel);
                    } else if (frame.event === 'inertia:live') {
                        window.__liveFrames.push(frame);
                        const scriptEl = document.querySelector('script[data-page]');
                        const pageData = scriptEl
                            ? JSON.parse(scriptEl.textContent || '{}')
                            : (window.history.state && window.history.state.page) || {};
                        const version =
                            (window.history.state &&
                                window.history.state.page &&
                                window.history.state.page.version) ||
                            pageData.version ||
                            '';
                        const resp = await fetch('/notes', {
                            headers: {
                                'X-Inertia': 'true',
                                'X-Inertia-Version': version,
                                'X-Inertia-Partial-Component': 'Notes',
                                'X-Inertia-Partial-Data': 'notes',
                                'Accept': 'application/json',
                            },
                        });
                        const payload = await resp.json();
                        window.__liveReloadedTitles = (payload.props.notes || []).map(
                            (n) => n.title
                        );
                    }
                });
                ws.addEventListener('error', () => {
                    clearTimeout(timer);
                    reject(new Error('WebSocket error'));
                });
            });
        }"""
    )
    assert subscribed == "notes"

    # Insert a note server-side and broadcast an `inertia:live` invalidation event.
    async with app.scope():
        await model.create(Note, {"title": "Live Broadcast Note", "body": "Pushed via Reverb"})
        await broadcast_live("notes", props=["notes"])

    await page.wait_for_function("() => window.__liveReloadedTitles !== null", timeout=5000)
    frames = await page.evaluate("window.__liveFrames")
    reloaded_titles = await page.evaluate("window.__liveReloadedTitles")

    assert len(frames) == 1
    assert frames[0]["event"] == "inertia:live"
    assert frames[0]["channel"] == "notes"
    assert frames[0]["data"]["props"] == ["notes"]
    assert "Live Broadcast Note" in reloaded_titles

    await page.evaluate("window.__karuWs && window.__karuWs.close()")
    assert console_errors == []
    assert page_errors == []
