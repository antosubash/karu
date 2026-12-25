"""In-process ASGI WebSocket driver for TestClient.websocket() (no server, no ports)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping
from typing import Any, Self
from urllib.parse import urlsplit

from karu._internal.json import decode_json, encode_json_str

__all__ = ["WebSocketClosed", "WebSocketSession"]


class WebSocketClosed(Exception):  # noqa: N818 - mirrors the transport event name
    """The server closed (or rejected) the WebSocket; ``code`` is the close code."""

    def __init__(self, code: int, reason: str = "") -> None:
        super().__init__(f"WebSocket closed with code {code}{f': {reason}' if reason else ''}")
        self.code = code
        self.reason = reason


class WebSocketSession:
    """Drive one WebSocket route on an ASGI app: ``async with client.websocket("/ws") as ws``."""

    __test__ = False

    def __init__(
        self,
        app: Any,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        cookies: Mapping[str, str] | None = None,
        base_url: str = "http://localhost",
        timeout: float = 5.0,
    ) -> None:
        base = urlsplit(base_url)
        parts = urlsplit(url)
        self._app = app
        self._timeout = timeout
        extra = {k.lower(): str(v) for k, v in (headers or {}).items()}
        # Caller headers replace the defaults (one Host; a Cookie header merges with the jar).
        host = extra.pop("host", None) or parts.netloc or base.netloc or "localhost"
        cookie_parts = [extra.pop("cookie")] if "cookie" in extra else []
        cookie_parts.extend(f"{k}={v}" for k, v in (cookies or {}).items())
        raw_headers = [(b"host", host.encode("latin-1"))]
        raw_headers.extend((k.encode("latin-1"), v.encode("latin-1")) for k, v in extra.items())
        if cookie_parts:
            raw_headers.append((b"cookie", "; ".join(cookie_parts).encode("latin-1")))
        secure = (parts.scheme or base.scheme) in ("https", "wss")
        self._scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "wss" if secure else "ws",
            "path": parts.path or "/",
            "raw_path": (parts.path or "/").encode(),
            "query_string": parts.query.encode(),
            "headers": raw_headers,
            "client": ("127.0.0.1", 50000),
            "server": (base.hostname or "localhost", base.port or (443 if secure else 80)),
            "subprotocols": [],
        }
        self._to_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._from_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self.close_code: int | None = None
        self.accepted = False

    async def __aenter__(self) -> Self:
        await self._to_app.put({"type": "websocket.connect"})
        self._task = asyncio.create_task(self._app(self._scope, self._to_app.get, self._put))
        first = await self._next_message()
        if first.get("type") == "websocket.close":
            self.close_code = int(first.get("code", 1000))
            await self._finish()
            raise WebSocketClosed(self.close_code, str(first.get("reason", "")))
        self.accepted = first.get("type") == "websocket.accept"
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.close_code is None:
            await self._to_app.put({"type": "websocket.disconnect", "code": 1000})
        await self._finish()

    async def _put(self, message: Any) -> None:
        sent = dict(message)
        await self._from_app.put(sent)
        if sent.get("type") == "websocket.close":
            # A server answers its own close with a disconnect, which ends the handler's loop.
            code = int(sent.get("code", 1000))
            await self._to_app.put({"type": "websocket.disconnect", "code": code})

    async def _next_message(self) -> dict[str, Any]:
        getter = asyncio.ensure_future(self._from_app.get())
        waiters: set[asyncio.Future[Any]] = {getter}
        if self._task is not None:
            waiters.add(self._task)
        done, _ = await asyncio.wait(
            waiters, timeout=self._timeout, return_when=asyncio.FIRST_COMPLETED
        )
        if getter in done:
            return getter.result()
        getter.cancel()
        if self._task is not None and self._task in done:
            self._task.result()  # re-raise the app's exception, if any
            return {"type": "websocket.close", "code": 1006}
        raise TimeoutError(f"No WebSocket message within {self._timeout}s.")

    async def _finish(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), self._timeout)
        except TimeoutError:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def send_text(self, data: str) -> None:
        await self._to_app.put({"type": "websocket.receive", "text": data})

    async def send_bytes(self, data: bytes) -> None:
        await self._to_app.put({"type": "websocket.receive", "bytes": data})

    async def send_json(self, data: Any) -> None:
        await self.send_text(encode_json_str(data))

    async def receive(self) -> dict[str, Any]:
        """Return the next ``websocket.send`` message; raise WebSocketClosed on close."""
        if self.close_code is not None:
            raise WebSocketClosed(self.close_code)
        message = await self._next_message()
        if message.get("type") == "websocket.close":
            self.close_code = int(message.get("code", 1000))
            raise WebSocketClosed(self.close_code, str(message.get("reason", "")))
        return message

    async def receive_text(self) -> str:
        message = await self.receive()
        text = message.get("text")
        return text if isinstance(text, str) else bytes(message.get("bytes") or b"").decode()

    async def receive_json(self) -> Any:
        return decode_json(await self.receive_text())

    async def close(self, code: int = 1000) -> None:
        """Send a client disconnect and wait for the handler to finish."""
        if self.close_code is None:
            self.close_code = code
            await self._to_app.put({"type": "websocket.disconnect", "code": code})
        await self._finish()
