"""``client.stream()``: incremental in-process reads of streaming/SSE responses (no buffering)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from typing import Any

import httpx2

from karu._internal.json import decode_json
from karu.testing.web import TestResponse

__all__ = ["ServerSentEvent", "StreamingTestResponse", "open_stream"]

type ASGIApp = Callable[[MutableMapping[str, Any], Any, Any], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ServerSentEvent:
    """One parsed SSE frame (``event`` defaults to ``"message"`` per the SSE spec)."""

    data: str = ""
    event: str = "message"
    id: str | None = None
    retry: int | None = None

    def json(self) -> Any:
        return decode_json(self.data)


class _QueueStream(httpx2.AsyncByteStream):
    def __init__(self, queue: asyncio.Queue[bytes | None]) -> None:
        self._queue = queue

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while (chunk := await self._queue.get()) is not None:
            if chunk:
                yield chunk


class StreamingTestResponse(TestResponse):
    """``TestResponse`` whose body is read incrementally (``aiter_*``/``sse()``/``aread()``)."""

    __test__ = False

    def aiter_bytes(self) -> AsyncIterator[bytes]:
        return self._response.aiter_bytes()

    def aiter_lines(self) -> AsyncIterator[str]:
        return self._response.aiter_lines()

    async def aread(self) -> bytes:
        """Read the rest of the body (blocks until the stream ends)."""
        return await self._response.aread()

    async def sse(self) -> AsyncIterator[ServerSentEvent]:
        """Yield parsed Server-Sent Events as they arrive (comments are skipped)."""
        data: list[str] = []
        fields: dict[str, str] = {}
        async for line in self._response.aiter_lines():
            if line == "":
                if data or fields:
                    retry = fields.get("retry", "")
                    yield ServerSentEvent(
                        data="\n".join(data),
                        event=fields.get("event") or "message",
                        id=fields.get("id"),
                        retry=int(retry) if retry.isdigit() else None,
                    )
                data, fields = [], {}
                continue
            if line.startswith(":"):
                continue
            name, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if name == "data":
                data.append(value)
            elif name in ("event", "id", "retry"):
                fields[name] = value


def _asgi_scope(request: httpx2.Request) -> dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": request.method,
        "headers": [(k.lower(), v) for (k, v) in request.headers.raw],
        "scheme": request.url.scheme,
        "path": request.url.path,
        "raw_path": request.url.raw_path.split(b"?")[0],
        "query_string": request.url.query,
        "server": (request.url.host, request.url.port),
        "client": ("127.0.0.1", 123),
        "root_path": "",
    }


@contextlib.asynccontextmanager
async def open_stream(
    app: ASGIApp, request: httpx2.Request, *, close_timeout: float = 5.0
) -> AsyncGenerator[httpx2.Response]:
    """Run ``app`` for ``request``; yield once headers arrive, disconnect the client on exit."""
    body = await request.aread()
    started: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
    disconnected = asyncio.Event()
    sent_body = False

    async def receive() -> dict[str, Any]:
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": body, "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start" and not started.done():
            started.set_result(dict(message))
        elif message["type"] == "http.response.body":
            await chunks.put(bytes(message.get("body", b"")))
            if not message.get("more_body", False):
                await chunks.put(None)

    async def run() -> None:
        try:
            await app(_asgi_scope(request), receive, send)
        except BaseException as exc:
            if not started.done():
                started.set_exception(exc)
            raise
        finally:
            await chunks.put(None)

    task = asyncio.create_task(run())
    try:
        start = await started
        yield httpx2.Response(
            int(start["status"]),
            headers=list(start.get("headers", [])),
            stream=_QueueStream(chunks),
            request=request,
        )
    finally:
        disconnected.set()
        if not task.done():
            done, _ = await asyncio.wait({task}, timeout=close_timeout)
            if not done:
                task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
