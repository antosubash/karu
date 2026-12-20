"""Shared fixtures for Relay tests (in-process tier + integration tier helpers)."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

RELAY_ROOT = Path(__file__).resolve().parent.parent
if str(RELAY_ROOT) not in sys.path:
    sys.path.insert(0, str(RELAY_ROOT))

from karu import App  # noqa: E402
from karu.config import Env, read_testing_env  # noqa: E402
from karu.crypt import generate_key  # noqa: E402
from relay.bootstrap import create_options  # noqa: E402

APP_KEY = generate_key()
REDIS_URL = "redis://127.0.0.1:6379/5"
PG_URL = "postgresql://postgres@127.0.0.1:5432/relay"


def relay_env(overrides: Mapping[str, str] | None = None) -> Env:
    values = {
        "APP_KEY": APP_KEY,
        "APP_URL": "http://localhost",
        "RELAY_BRIDGE": "memory",
        "RELAY_NODE_ID": "node-test",
        "RELAY_HEARTBEAT": "0.05s",
        "RELAY_PRESENCE_TTL": "5s",
    }
    values.update(overrides or {})
    return read_testing_env(values, root=RELAY_ROOT)


def make_app(overrides: Mapping[str, str] | None = None, *, services: tuple[Any, ...] = ()) -> App:
    return App(create_options(relay_env(overrides), services=services))


def tcp_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def redis_available() -> bool:
    return tcp_open("127.0.0.1", 6379)


def postgres_available() -> bool:
    return tcp_open("127.0.0.1", 5432)


class WsClosedError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"closed with {code}")
        self.code = code


class AsgiWs:
    """Drive an App's WebSocket route over raw ASGI (TestClient has no WS support)."""

    def __init__(self, app: App, path: str, query: str = "") -> None:
        self._app = app
        self._path = path
        self._query = query
        self._to_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._from_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self.frames: list[dict[str, Any]] = []
        self.close_code: int | None = None

    async def connect(self) -> dict[str, Any]:
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": self._path,
            "raw_path": self._path.encode(),
            "query_string": self._query.encode(),
            "headers": [(b"host", b"localhost")],
            "client": ("127.0.0.1", 50000),
        }
        await self._to_app.put({"type": "websocket.connect"})
        self._task = asyncio.create_task(self._app(scope, self._to_app.get, self._send))
        first = await asyncio.wait_for(self._from_app.get(), 5)
        if first["type"] == "websocket.close":
            raise WsClosedError(first.get("code", 1000))
        return await self.recv()  # welcome frame

    async def _send(self, message: Any) -> None:
        await self._from_app.put(dict(message))

    async def send(self, obj: Any) -> None:
        await self._to_app.put({"type": "websocket.receive", "text": json.dumps(obj)})

    async def recv(self, timeout: float = 5.0) -> dict[str, Any]:
        msg = await asyncio.wait_for(self._from_app.get(), timeout)
        if msg["type"] == "websocket.close":
            self.close_code = msg.get("code", 1000)
            raise WsClosedError(self.close_code or 1000)
        frame = json.loads(msg["text"])
        self.frames.append(frame)
        return frame

    async def expect(
        self, pred: Callable[[dict[str, Any]], bool], timeout: float = 5.0
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            frame = await self.recv(max(0.01, deadline - loop.time()))
            if pred(frame):
                return frame

    async def call(self, obj: dict[str, Any], event: str | None = None) -> dict[str, Any]:
        ref = obj.setdefault("ref", f"r{id(obj)}")
        await self.send(obj)
        return await self.expect(
            lambda f: f.get("ref") == ref and (not event or f["event"] == event)
        )

    async def close(self) -> None:
        await self._to_app.put({"type": "websocket.disconnect", "code": 1000})
        if self._task is not None:
            await asyncio.wait_for(self._task, 5)


@pytest.fixture
async def ws_clients() -> AsyncIterator[list[AsgiWs]]:
    clients: list[AsgiWs] = []
    yield clients
    for c in clients:
        if c._task is not None and not c._task.done():
            await c.close()
