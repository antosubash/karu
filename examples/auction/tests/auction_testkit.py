"""Helpers shared by the auction tests (uniquely named so it never clashes with other apps)."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from auction.bootstrap import create_options
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.testing import TestClient, TestResponse

TEST_ENV = {
    "APP_KEY": generate_key(),
    "HASH_TIME_COST": "1",
    "HASH_MEMORY_COST": "8192",
    "HASH_PARALLELISM": "1",
    "MAIL_MAILER": "memory",
    "AUCTION_RELAY_INTERVAL": "0",
    "AUCTION_SSE_POLL_INTERVAL": "0.01",
    "AUCTION_SSE_MAX_SECONDS": "2",
}


class Account:
    """A registered user plus ready-made auth headers."""

    def __init__(self, data: dict[str, Any], password: str) -> None:
        self.id: int = data["user"]["id"]
        self.email: str = data["user"]["email"]
        self.token: str = data["token"]
        self.password = password
        self.headers = {"Authorization": f"Bearer {self.token}"}


async def signup(client: TestClient, name: str, *, password: str = "correct-horse-1") -> Account:
    email = f"{name.lower().replace(' ', '.')}@example.com"
    res: TestResponse = await client.post_json(
        "/api/auth/register", {"name": name, "email": email, "password": password}
    )
    res.assert_created()
    return Account(res.json(), password)


async def new_auction(
    client: TestClient, seller: Account, *, start: int = 1000, minutes: int = 60, **extra: Any
) -> dict[str, Any]:
    res = await client.post(
        "/api/auctions",
        json={
            "title": "Vintage Clock",
            "starting_price": start,
            "duration_minutes": minutes,
            **extra,
        },
        headers=seller.headers,
    )
    res.assert_created()
    return res.json()


def build_client(**overrides: str) -> TestClient:
    """An *unstarted* ``TestClient`` on in-memory SQLite + memory cache/queue."""
    return TestClient(create_options(read_testing_env({**TEST_ENV, **overrides})))


class WSSession:
    """Drive the app's WebSocket route in-process over raw ASGI (no sockets needed)."""

    def __init__(self, client: TestClient, query: str = "") -> None:
        self._app = client.app
        self._query = query.encode()
        self._inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> WSSession:
        scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": "/ws",
            "raw_path": b"/ws",
            "query_string": self._query,
            "headers": [(b"host", b"localhost")],
            "client": ("127.0.0.1", 50000),
            "subprotocols": [],
        }
        self._inbox.put_nowait({"type": "websocket.connect"})

        async def receive() -> MutableMapping[str, Any]:
            return await self._inbox.get()

        async def send(message: MutableMapping[str, Any]) -> None:
            await self._outbox.put(dict(message))

        self._task = asyncio.create_task(self._app(scope, receive, send))
        accept = await self._next()
        if accept["type"] != "websocket.accept":
            raise RuntimeError(f"handshake refused: {accept}")
        return self

    async def _next(self, timeout: float = 2.0) -> dict[str, Any]:
        return await asyncio.wait_for(self._outbox.get(), timeout)

    async def send(self, **frame: Any) -> None:
        await self._inbox.put({"type": "websocket.receive", "text": json.dumps(frame)})

    async def recv(self, timeout: float = 2.0) -> dict[str, Any]:
        msg = await self._next(timeout)
        if msg["type"] != "websocket.send":
            raise RuntimeError(f"unexpected frame {msg}")
        return json.loads(msg["text"])  # type: ignore[no-any-return]

    async def recv_event(self, event: str, timeout: float = 2.0) -> dict[str, Any]:
        """Receive frames until one with ``event`` arrives (skips unrelated ones)."""
        while True:
            frame = await self.recv(timeout)
            if frame.get("event") == event:
                return frame

    async def expect_silence(self, timeout: float = 0.15) -> None:
        try:
            msg = await self._next(timeout)
        except TimeoutError:
            return
        raise AssertionError(f"expected no frame, got {msg}")

    async def __aexit__(self, *exc: object) -> None:
        await self._inbox.put({"type": "websocket.disconnect", "code": 1000})
        if self._task is not None:
            await asyncio.wait_for(self._task, 3.0)
