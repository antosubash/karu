"""Round-5 web regressions: |json filter, public asset mounts, WebSocket Origin checks."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from karu import Options, Routes
from karu.config.env import read_testing_env
from karu.testing import TestClient
from karu.testing.websocket import WebSocketClosed
from karu.view import ViewEngine
from karu.web import Request, Response, public_asset_handler

# --- polls#7: a Markup-returning |json filter ---------------------------------------------------


def test_json_filter_is_registered_and_survives_autoescape(tmp_path: Path) -> None:
    (tmp_path / "page.html").write_text(
        "<script>window.S = {{ state|json }};</script><div data-s='{{ state|json }}'></div>"
    )
    engine = ViewEngine(tmp_path)
    state = {
        "a": "</script><b>",
        "q": 'it\'s "x"',
        "at": datetime(2026, 1, 2, tzinfo=UTC),
        "n": Decimal("1.50"),
    }
    out = engine.render("page", {"state": state})
    assert "&#34;" not in out and "&quot;" not in out
    assert "</script><b>" not in out
    assert "it's" not in out  # single quotes escaped for attribute use
    assert '"a":"\\u003c/script\\u003e\\u003cb\\u003e"' in out
    assert "2026-01-02" in out and "1.50" in out


# --- polls#8: public_asset_handler mounted at an allowed directory ------------------------------


async def test_public_asset_handler_mounted_at_prefix_dir(tmp_path: Path) -> None:
    (tmp_path / "js").mkdir()
    (tmp_path / "js" / "room.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("nope")

    def routes(r: Any) -> None:
        r.get("/js/{path:path}", public_asset_handler(tmp_path))
        r.get("/static/{path:path}", public_asset_handler(tmp_path))
        r.get("/files/{path:path}", public_asset_handler(tmp_path))

    async with TestClient(Options(env=read_testing_env(), routes=Routes(web=routes))) as client:
        assert (await client.get("/js/room.js")).text == "console.log(1)"
        assert (await client.get("/static/js/room.js")).text == "console.log(1)"
        outside = await client.get("/files/secret.txt")
        assert outside.status_code == 404
        assert outside.headers["x-karu-reason"] == "asset-prefix-not-allowed"
        missing = await client.get("/js/missing.js")
        assert missing.status_code == 404
        assert missing.headers["x-karu-reason"] == "asset-not-found"


# --- polls#12: WebSocket handshakes check Origin ------------------------------------------------


def _ws_app(allowed_origins: tuple[str, ...] = ()) -> Options:
    from dataclasses import replace

    def routes(r: Any) -> None:
        async def echo(ws: Any) -> None:
            await ws.accept()
            await ws.send_text("hi")

        r.websocket("/ws", echo)

        async def ok(req: Request) -> Response:
            raise AssertionError("unused")

        r.get("/", ok)

    return Options(
        env=read_testing_env({"APP_URL": "https://app.test"}),
        configure=lambda cfg, _: replace(
            cfg, broadcast=replace(cfg.broadcast, allowed_origins=allowed_origins)
        ),
        routes=Routes(web=routes),
    )


async def _connect(client: TestClient, headers: dict[str, str]) -> str:
    async with client.websocket("/ws", headers=headers) as ws:
        return await ws.receive_text()


async def test_websocket_rejects_cross_site_origin() -> None:
    async with TestClient(_ws_app()) as client:
        with pytest.raises(WebSocketClosed) as info:
            await _connect(client, {"Origin": "https://evil.example"})
        assert info.value.code == 1008
        assert info.value.reason == "websocket-origin-not-allowed"
        assert await _connect(client, {}) == "hi"  # non-browser client: no Origin
        assert await _connect(client, {"Origin": "https://app.test"}) == "hi"  # APP_URL
        assert await _connect(client, {"Origin": "http://localhost"}) == "hi"  # same origin


async def test_websocket_allowed_origins_option() -> None:
    async with TestClient(_ws_app(("https://embed.example",))) as client:
        assert await _connect(client, {"Origin": "https://embed.example"}) == "hi"
        with pytest.raises(WebSocketClosed):
            await _connect(client, {"Origin": "https://evil.example"})
    async with TestClient(_ws_app(("*",))) as client:
        assert await _connect(client, {"Origin": "https://evil.example"}) == "hi"
