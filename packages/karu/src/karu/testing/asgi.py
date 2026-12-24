"""Tier-2 direct ASGI 3.0 test harness for streaming, timeouts, disconnects, and lifespan."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from karu.web.form import encode_raw_path

__all__ = ["ASGIResult", "call_asgi", "run_lifespan"]


@dataclass(slots=True)
class ASGIResult:
    """Captured ASGI HTTP exchange result."""

    status: int
    headers: list[tuple[str, str]]
    body: bytes
    messages: list[dict[str, Any]] = field(default_factory=list)
    disconnected: bool = False

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def header(self, name: str) -> str | None:
        target = name.lower()
        for key, value in reversed(self.headers):
            if key.lower() == target:
                return value
        return None


def _normalize_headers(
    headers: Mapping[str, str] | Sequence[tuple[str | bytes, str | bytes]],
    *,
    default_host: str,
) -> list[tuple[bytes, bytes]]:
    raw: list[tuple[bytes, bytes]] = []
    has_host = False
    items = headers.items() if isinstance(headers, Mapping) else headers
    for key, val in items:
        k_bytes = key if isinstance(key, bytes) else key.encode("latin-1")
        v_bytes = val if isinstance(val, bytes) else val.encode("latin-1")
        if k_bytes.lower() == b"host":
            has_host = True
        raw.append((k_bytes.lower(), v_bytes))
    if not has_host:
        raw.append((b"host", default_host.encode("latin-1")))
    return raw


async def call_asgi(
    app: Any,
    method: str = "GET",
    path: str = "/",
    *,
    headers: Mapping[str, str] | Sequence[tuple[str | bytes, str | bytes]] = (),
    body_chunks: Sequence[bytes] = (),
    chunk_delay: float = 0.0,
    disconnect_after_messages: int | None = None,
    query_string: bytes = b"",
    client: tuple[str, int] = ("127.0.0.1", 12345),
    scheme: str = "http",
    raw_path: bytes | None = None,
) -> ASGIResult:
    """Invoke an ASGI 3.0 callable directly with fine-grained body and disconnect control."""
    raw_headers = _normalize_headers(headers, default_host="localhost")
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": scheme,
        "path": path,
        "raw_path": raw_path if raw_path is not None else encode_raw_path(path),
        "query_string": query_string,
        "root_path": "",
        "headers": raw_headers,
        "client": client,
        "server": ("localhost", 443 if scheme == "https" else 80),
    }

    chunks = tuple(body_chunks)
    chunk_idx = 0
    empty_sent = False
    disconnect_event = asyncio.Event()
    body_messages_sent = 0
    messages: list[dict[str, Any]] = []
    resp_headers: list[tuple[str, str]] = []
    body_parts: list[bytes] = []
    status = 500
    did_disconnect = False

    async def receive() -> dict[str, Any]:
        nonlocal chunk_idx, empty_sent
        if chunks:
            if chunk_idx < len(chunks):
                if chunk_delay > 0:
                    await asyncio.sleep(chunk_delay)
                chunk = chunks[chunk_idx]
                chunk_idx += 1
                return {
                    "type": "http.request",
                    "body": chunk,
                    "more_body": chunk_idx < len(chunks),
                }
            await disconnect_event.wait()
            return {"type": "http.disconnect"}

        if not empty_sent:
            empty_sent = True
            if chunk_delay > 0:
                await asyncio.sleep(chunk_delay)
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect_event.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status, body_messages_sent, did_disconnect
        messages.append(message)
        msg_type = message.get("type")
        if msg_type == "http.response.start":
            status = int(message.get("status", 500))
            resp_headers.extend(
                (k.decode("latin-1"), v.decode("latin-1")) for k, v in message.get("headers", ())
            )
        elif msg_type == "http.response.body":
            chunk = bytes(message.get("body", b""))
            if chunk:
                body_parts.append(chunk)
            body_messages_sent += 1
            if (
                disconnect_after_messages is not None
                and body_messages_sent >= disconnect_after_messages
                and not disconnect_event.is_set()
            ):
                did_disconnect = True
                disconnect_event.set()

    await app(scope, receive, send)
    return ASGIResult(
        status=status,
        headers=resp_headers,
        body=b"".join(body_parts),
        messages=messages,
        disconnected=did_disconnect,
    )


async def _next_message(
    from_app: asyncio.Queue[dict[str, Any]], task: asyncio.Task[None]
) -> dict[str, Any]:
    """Return the app's next message; raise when the app ends without sending one."""
    getter = asyncio.ensure_future(from_app.get())
    await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
    if getter.done():
        return getter.result()
    getter.cancel()
    task.result()  # raises the app's own error, if it had one
    raise RuntimeError("The ASGI app returned without completing its lifespan.")


@contextlib.asynccontextmanager
async def run_lifespan(app: Any) -> AsyncGenerator[dict[str, bool]]:
    """Run ASGI lifespan.startup and lifespan.shutdown around an async context block."""
    to_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    from_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    state = {"started": False, "stopped": False}
    scope: dict[str, Any] = {
        "type": "lifespan",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
    }

    async def receive() -> dict[str, Any]:
        return await to_app.get()

    async def send(message: dict[str, Any]) -> None:
        await from_app.put(message)

    task = asyncio.create_task(app(scope, receive, send))
    await to_app.put({"type": "lifespan.startup"})
    startup_msg = await _next_message(from_app, task)
    if startup_msg.get("type") == "lifespan.startup.failed":
        await task
        raise RuntimeError(f"ASGI lifespan startup failed: {startup_msg.get('message', '')}")
    state["started"] = True
    try:
        yield state
    finally:
        await to_app.put({"type": "lifespan.shutdown"})
        shutdown_msg = await _next_message(from_app, task)
        await task
        if shutdown_msg.get("type") == "lifespan.shutdown.failed":
            raise RuntimeError(f"ASGI lifespan shutdown failed: {shutdown_msg.get('message', '')}")
        state["stopped"] = True
