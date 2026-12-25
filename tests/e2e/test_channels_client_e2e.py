"""The starter's JavaScript channel client against a real server, in a real browser."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from browser_helpers import is_ci

# The server and its live routes are those of the starter's own browser tests.
from test_starter_browser_e2e import starter_server

from app.bootstrap import STARTER_ROOT
from karu import App, auth, broadcast
from karu.broadcast import PrivateChannel

__all__ = ["starter_server"]

LIB = STARTER_ROOT / "resources" / "js" / "lib"


@pytest.fixture(scope="module")
def client_bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The two clients as one script that sets ``window.karu``."""
    pnpm = shutil.which("pnpm")
    if pnpm is None or not (STARTER_ROOT / "node_modules").is_dir():
        missing = "pnpm and the starter's node_modules are needed"
        if is_ci():
            pytest.fail(missing)
        pytest.skip(missing)
    out = tmp_path_factory.mktemp("channels")
    entry = out / "entry.ts"
    entry.write_text(
        "".join(
            f"export {{ {name} }} from {json.dumps(str(LIB / name))};\n"
            for name in ("karuChannels", "karuLive")
        ),
        encoding="utf-8",
    )
    config = out / "vite.config.mjs"
    build = {
        "outDir": str(out / "dist"),
        "lib": {"entry": str(entry), "name": "karu", "formats": ["iife"], "fileName": "karu"},
    }
    define = {"process.env.NODE_ENV": json.dumps("production")}
    config.write_text(
        f"export default {json.dumps({'build': build, 'define': define, 'publicDir': False})};\n",
        encoding="utf-8",
    )
    subprocess.run(  # noqa: S603 - our own arguments
        [pnpm, "exec", "vite", "build", "--config", str(config)],
        cwd=STARTER_ROOT,
        check=True,
        capture_output=True,
    )
    return out / "dist" / "karu.iife.js"


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.02)


async def _open(page: Any, url: str, bundle: Path) -> None:
    await page.goto(url, wait_until="networkidle")
    await page.add_script_tag(path=str(bundle))


async def _sees(page: Any, expression: str) -> None:
    await page.wait_for_function(expression, timeout=10_000)


_JOIN_ROOM = """() => {
    window.seen = { members: [], events: [], all: [], refused: 0 };
    window.channels = window.karu.karuChannels();
    window.room = window.channels
        .presence("room.1")
        .onMembers((members) => (window.seen.members = members.map((m) => m.info.name)))
        .listen("Moved", (data) => window.seen.events.push(data.card))
        .onRefused(() => (window.seen.refused += 1));
}"""


@pytest.mark.e2e
async def test_presence_members_events_and_leaving(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
    client_bundle: Path,
) -> None:
    base_url, app = starter_server
    page, _console_errors, page_errors = browser_page
    names = iter(["Ada", "Ben"])

    def join(_requester: object, id: str) -> dict[str, object]:
        name = next(names)
        return {"id": name, "info": {"name": name}}

    app.reverb.authorize("presence-room.{id}", join)
    await _open(page, f"{base_url}/", client_bundle)
    await page.evaluate(_JOIN_ROOM)
    await _sees(page, "String(window.seen.members) === 'Ada'")

    second = await page.context.new_page()
    await _open(second, f"{base_url}/", client_bundle)
    await second.evaluate(_JOIN_ROOM)
    await _sees(page, "String(window.seen.members) === 'Ada,Ben'")
    await _sees(second, "window.seen.members.length === 2")

    async with app.scope():
        await app.broadcaster.publish(["presence-room.1"], "Moved", {"card": 7})
    await _sees(page, "String(window.seen.events) === '7'")

    await second.evaluate("window.room.leave()")
    await _sees(page, "String(window.seen.members) === 'Ada'")
    await page.evaluate("window.room.leave()")
    await _until(lambda: app.reverb.connection_count() == 0)
    assert page_errors == []


@pytest.mark.e2e
async def test_a_user_whose_access_ends_hears_no_more(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
    client_bundle: Path,
) -> None:
    base_url, app = starter_server
    page, _console_errors, page_errors = browser_page
    signed_in: list[Any] = []

    def own_notifications(_requester: object, id: str) -> bool:
        user = auth.user()
        if user is None or str(user.id) != id:
            return False
        signed_in.append(user)
        return True

    def room(_requester: object, id: str) -> dict[str, object] | bool:
        user = auth.user()
        return False if user is None else {"id": user.id, "info": {"name": user.name}}

    app.reverb.authorize("private-users.{id}", own_notifications)
    app.reverb.authorize("presence-room.{id}", room)
    await page.goto(f"{base_url}/log-in", wait_until="networkidle")
    await page.add_script_tag(path=str(client_bundle))
    await page.evaluate(_JOIN_ROOM)
    await page.evaluate(
        "() => window.channels.notifications(1)"
        ".listenAll((event) => window.seen.all.push(event))"
        ".onRefused(() => (window.seen.refused += 1))"
    )
    await _sees(page, "String(window.seen.members) === 'Ada'")
    await _until(lambda: "private-users.1" in app.reverb.channels())
    async with app.scope():
        await app.broadcaster.publish(["private-users.1"], "InvoicePaid", {})
    await _sees(page, "String(window.seen.all) === 'InvoicePaid'")

    async with app.scope():
        await broadcast.remove_from_channel(PrivateChannel("users.1"), signed_in[0])
    await _sees(page, "window.seen.refused === 1")

    # Logging out closes the socket; the client connects again and is refused what needs a user.
    await page.evaluate("fetch('/log-out')")
    await _sees(page, "window.seen.refused >= 3 && window.seen.members.length === 0")
    assert app.reverb.channels() == []
    assert page_errors == []


@pytest.mark.e2e
async def test_live_props_and_channels_share_one_socket(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
    client_bundle: Path,
) -> None:
    base_url, app = starter_server
    page, _console_errors, page_errors = browser_page
    await _open(page, f"{base_url}/", client_bundle)
    await page.evaluate(
        """() => {
            window.seen = { live: 0, channel: 0, connected: [] };
            const live = window.karu.karuLive();
            live.onStatusChange((connected) => window.seen.connected.push(connected));
            window.stopLive = live.subscribe(
                { type: "public", name: "board" }, "Moved", () => (window.seen.live += 1));
            window.board = window.karu.karuChannels().channel("board")
                .listen("Moved", () => (window.seen.channel += 1));
        }"""
    )
    await _until(lambda: "board" in app.reverb.channels())
    await _sees(page, "String(window.seen.connected) === 'true'")
    assert app.reverb.connection_count() == 1

    async def move() -> None:
        async with app.scope():
            await app.broadcaster.publish(["board"], "Moved", {})

    await move()
    await _sees(page, "window.seen.live === 1 && window.seen.channel === 1")
    await page.evaluate("window.board.leave()")
    await move()
    await _sees(page, "window.seen.live === 2")
    assert await page.evaluate("window.seen.channel") == 1
    await page.evaluate("window.stopLive()")
    await _until(lambda: app.reverb.connection_count() == 0)
    assert page_errors == []


_LIVE_BESIDE_A_CHANNEL = """() => {
    window.seen = { live: 0, connected: [] };
    window.other = window.karu.karuChannels().channel("other");
    window.live = window.karu.karuLive();
    window.live.onStatusChange((connected) => window.seen.connected.push(connected));
    window.watch = () => (window.stopLive = window.live.subscribe(
        { type: "public", name: "board" }, "Moved", () => (window.seen.live += 1)));
    window.watch();
}"""


async def _drop_sockets(app: App) -> None:
    for connection in list(app.reverb._by_socket.values()):
        await connection.ws.close()
    await _until(lambda: app.reverb.connection_count() == 0)


@pytest.mark.e2e
async def test_live_props_opened_after_an_unseen_outage_are_reloaded(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
    client_bundle: Path,
) -> None:
    base_url, app = starter_server
    page, _console_errors, page_errors = browser_page
    await _open(page, f"{base_url}/", client_bundle)
    await page.evaluate(_LIVE_BESIDE_A_CHANNEL)
    await _sees(page, "String(window.seen.connected) === 'true'")

    # No live props while the connection drops, so Inertia hears nothing of it.
    await page.evaluate("window.stopLive()")
    await _drop_sockets(app)
    await page.wait_for_timeout(100)
    await page.evaluate("void window.watch()")
    await _sees(page, "window.seen.live === 1")
    assert page_errors == []


@pytest.mark.e2e
async def test_leaving_live_props_while_disconnected_reports_no_connection(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
    client_bundle: Path,
) -> None:
    base_url, app = starter_server
    page, _console_errors, page_errors = browser_page
    await _open(page, f"{base_url}/", client_bundle)
    await page.evaluate(_LIVE_BESIDE_A_CHANNEL)
    await _sees(page, "String(window.seen.connected) === 'true'")

    await _drop_sockets(app)
    await _sees(page, "String(window.seen.connected) === 'true,false'")
    await page.evaluate("window.stopLive()")
    assert await page.evaluate("String(window.seen.connected)") == "true,false"
    await page.evaluate("void window.watch()")
    await _sees(page, "String(window.seen.connected) === 'true,false,true'")
    assert await page.evaluate("window.seen.live") == 0  # Inertia reloads on the report
    assert page_errors == []


@pytest.mark.e2e
async def test_a_handler_that_throws_stops_neither_the_others_nor_the_socket(
    starter_server: tuple[str, App],
    browser_page: tuple[Any, list[str], list[str]],
    client_bundle: Path,
) -> None:
    base_url, app = starter_server
    page, _console_errors, page_errors = browser_page
    app.reverb.authorize("presence-room.{id}", lambda _r, id: {"id": 1, "info": {"name": "Ada"}})
    await _open(page, f"{base_url}/", client_bundle)
    await page.evaluate(
        """() => {
            window.seen = { events: 0, rosters: [] };
            const channels = window.karu.karuChannels();
            const fail = () => { throw new Error("boom"); };
            channels.presence("room.1").onMembers(fail).listen("Moved", fail);
            channels.presence("room.1")
                .onMembers((members) => window.seen.rosters.push(members.length))
                .listen("Moved", () => (window.seen.events += 1));
        }"""
    )
    await _sees(page, "String(window.seen.rosters) === '1'")
    await _drop_sockets(app)
    await _sees(page, "String(window.seen.rosters) === '1,0,1'")
    async with app.scope():
        await app.broadcaster.publish(["presence-room.1"], "Moved", {})
    await _sees(page, "window.seen.events === 1")
    assert page_errors and all("boom" in error for error in page_errors)
