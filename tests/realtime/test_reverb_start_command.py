"""Tests for the standalone ``reverb:start`` console command and ASGI wrapper."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from karu import App, Options, Routes
from karu.console import help_text
from karu.console.builtin import default_commands
from karu.reverb import commands as reverb_commands
from karu.reverb.commands import (
    DEFAULT_REVERB_PATH,
    DEFAULT_REVERB_PORT,
    ReverbStartCommand,
    build_reverb_asgi_app,
)
from karu.testing import TestClient, call_asgi


def test_reverb_start_registered_in_default_commands() -> None:
    by_name = {cmd.name: cmd for cmd in default_commands()}
    assert "reverb:start" in by_name
    cmd = by_name["reverb:start"]
    assert isinstance(cmd, ReverbStartCommand)
    assert "--host" in help_text(cmd)
    assert "--port" in help_text(cmd)
    assert "--path" in help_text(cmd)


async def test_reverb_start_uses_defaults_and_graceful_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class _FakeServer:
        on_exit: Any = None

        def __init__(self, config: Any) -> None:
            captured["config"] = config

        async def serve(self) -> None:
            captured["served"] = True
            captured["on_exit"] = self.on_exit

    monkeypatch.setattr(reverb_commands, "GracefulServer", _FakeServer)

    async with TestClient(Options()) as client:
        res = await client.command().run("reverb:start")
        assert res.exit_code == 0
        assert captured.get("served") is True
        assert captured.get("on_exit") == client.app.stop_event.set
        cfg = captured["config"]
        assert cfg.host == client.app.config.server.host
        assert cfg.port == DEFAULT_REVERB_PORT
        assert cfg.proxy_headers is False
        assert f":{DEFAULT_REVERB_PORT}{DEFAULT_REVERB_PATH}" in res.output


async def test_reverb_start_custom_flags_and_invalid_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class _FakeServer:
        on_exit: Any = None

        def __init__(self, config: Any) -> None:
            captured["config"] = config

        async def serve(self) -> None:
            captured["served"] = True
            captured["on_exit"] = self.on_exit

    monkeypatch.setattr(reverb_commands, "GracefulServer", _FakeServer)

    async with TestClient(Options()) as client:
        ok = await client.command().run(
            "reverb:start", "--host=127.0.0.2", "--port=9090", "--path=/realtime"
        )
        assert ok.exit_code == 0
        assert captured["config"].host == "127.0.0.2"
        assert captured["config"].port == 9090
        assert "ws://127.0.0.2:9090/realtime" in ok.output

        bad = await client.command().run("reverb:start", "--port=not-a-port")
        assert bad.exit_code == 2
        assert "'--port'" in bad.output

        out_of_range = await client.command().run("reverb:start", "--port=70000")
        assert out_of_range.exit_code == 2
        assert "'--port'" in out_of_range.output


async def test_reverb_asgi_wrapper_http_probes_and_websocket_protocol() -> None:
    app = App(Options(routes=Routes(health="/up", ready="/ready")))
    asgi = build_reverb_asgi_app(app, ws_path="/ws")

    up = await call_asgi(asgi, path="/up")
    assert up.status == 200
    assert up.text == "ok"

    ready = await call_asgi(asgi, path="/ready")
    assert ready.status == 200
    assert json.loads(ready.text)["status"] == "ok"

    missing = await call_asgi(asgi, path="/unknown")
    assert missing.status == 404

    # Wrong WebSocket path closes cleanly with 1000
    closed_msgs: list[dict[str, Any]] = []

    async def _noop_receive() -> dict[str, Any]:
        return {"type": "websocket.connect"}

    async def _capture_send(msg: dict[str, Any]) -> None:
        closed_msgs.append(msg)

    await asgi(
        {"type": "websocket", "path": "/wrong", "headers": [], "scheme": "ws"},
        _noop_receive,
        _capture_send,
    )
    assert closed_msgs == [{"type": "websocket.close", "code": 1000}]

    # Matching WebSocket path runs karu.reverb.serve: established + ping -> pong
    incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    outgoing: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    await incoming.put({"type": "websocket.connect"})
    await incoming.put(
        {"type": "websocket.receive", "text": json.dumps({"event": "karu:ping", "data": {}})}
    )

    task = asyncio.create_task(
        asgi(
            {
                "type": "websocket",
                "path": "/ws",
                "headers": [(b"host", b"localhost")],
                "scheme": "ws",
                "client": ("127.0.0.1", 12345),
            },
            incoming.get,
            outgoing.put,
        )
    )
    try:
        accepted = await asyncio.wait_for(outgoing.get(), timeout=2.0)
        assert accepted["type"] == "websocket.accept"

        established_raw = await asyncio.wait_for(outgoing.get(), timeout=2.0)
        established = json.loads(established_raw["text"])
        assert established["event"] == "karu:connection_established"
        assert "socket_id" in established["data"]

        pong_raw = await asyncio.wait_for(outgoing.get(), timeout=2.0)
        pong = json.loads(pong_raw["text"])
        assert pong["event"] == "karu:pong"

        await incoming.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, timeout=2.0)
    finally:
        if not task.done():
            task.cancel()
        await app.close()


async def test_reverb_asgi_enforces_trust_hosts_and_origin_policy() -> None:
    from karu.middleware.security import TrustHosts

    app = App(Options(middleware=lambda m: m.global_.append(TrustHosts(("allowed.test",)))))
    asgi = build_reverb_asgi_app(app, ws_path="/ws")

    async def _noop_receive() -> dict[str, Any]:
        return {"type": "websocket.connect"}

    try:
        # Untrusted Host + matching Origin must still be rejected by TrustHosts
        untrusted_msgs: list[dict[str, Any]] = []

        async def _capture_untrusted(msg: dict[str, Any]) -> None:
            untrusted_msgs.append(msg)

        await asgi(
            {
                "type": "websocket",
                "path": "/ws",
                "headers": [(b"host", b"evil.test"), (b"origin", b"http://evil.test")],
                "scheme": "ws",
                "client": ("127.0.0.1", 12345),
            },
            _noop_receive,
            _capture_untrusted,
        )
        assert untrusted_msgs == [{"type": "websocket.close", "code": 1008}]

        # Trusted Host + cross-origin Origin must be rejected by origin policy
        bad_origin_msgs: list[dict[str, Any]] = []

        async def _capture_origin(msg: dict[str, Any]) -> None:
            bad_origin_msgs.append(msg)

        await asgi(
            {
                "type": "websocket",
                "path": "/ws",
                "headers": [(b"host", b"allowed.test"), (b"origin", b"http://evil.test")],
                "scheme": "ws",
                "client": ("127.0.0.1", 12345),
            },
            _noop_receive,
            _capture_origin,
        )
        assert len(bad_origin_msgs) == 1
        assert bad_origin_msgs[0]["type"] == "websocket.close"
        assert bad_origin_msgs[0]["code"] == 1008
    finally:
        await app.close()


async def test_reverb_start_console_arun_manages_lifespan_without_double_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from karu.console.runner import Console

    events: list[str] = []

    class _FakeServer:
        def __init__(self, config: Any, *, on_exit: Any = None) -> None:
            self.config = config
            self.on_exit = on_exit

        async def serve(self) -> None:
            events.append("served")

    monkeypatch.setattr(reverb_commands, "GracefulServer", _FakeServer)

    async def _on_startup() -> None:
        events.append("startup")

    async def _on_shutdown() -> None:
        events.append("shutdown")

    def _register(r: Any) -> None:
        r.on_startup(_on_startup)
        r.on_shutdown(_on_shutdown)

    app = App(Options(register=_register))
    try:
        console = Console(app=app, commands=app.commands)
        bad_rc = await console.arun(["reverb:start", "--port=bad"], enter_app=True)
        assert bad_rc == 2
        assert events == []

        ok_rc = await console.arun(["reverb:start"], enter_app=True)
        assert ok_rc == 0
        assert events == ["served"]
    finally:
        await app.close()
