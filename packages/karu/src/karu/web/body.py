"""Streaming ASGI request body guard with byte caps, per-chunk timeouts, and peek replay."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from karu._internal.errors import (
    ClientDisconnectedError,
    PayloadTooLargeError,
    RequestTimeoutError,
)

READ_AHEAD = 65536

type ASGIReceive = Callable[[], Awaitable[dict[str, Any]]]

__all__ = ["ASGIReceive", "BoundedReceive", "Limits"]


@dataclass(frozen=True, slots=True)
class Limits:
    """Optional per-route body and upload size limits."""

    body: int | None = None
    uploads: int | None = None
    max_files: int = 1000
    max_fields: int = 1000


class BoundedReceive:
    """Single wrapper around ASGI receive() enforcing size caps, timeouts, and lossless peek.

    Every chunk goes through one buffer, so ``peek()``, the body readers and
    ``watch_disconnect()`` can overlap without losing or reordering body bytes.
    """

    __slots__ = (
        "_body_timeout",
        "_buffer",
        "_buffer_taken",
        "_bytes_read",
        "_cached_body",
        "_content_length",
        "_eof",
        "_max_bytes",
        "_raw_receive",
        "_receive_lock",
        "_stream_started",
        "_truncated",
        "disconnected",
    )

    def __init__(
        self,
        receive: ASGIReceive,
        *,
        max_bytes: int,
        body_timeout: float = 60.0,
        content_length: int | None = None,
        disconnect_event: asyncio.Event | None = None,
    ) -> None:
        self._raw_receive = receive
        self._max_bytes = max_bytes
        self._body_timeout = body_timeout
        self._content_length = content_length
        self.disconnected: asyncio.Event = (
            disconnect_event if disconnect_event is not None else asyncio.Event()
        )
        self._bytes_read: int = 0
        self._buffer: bytearray = bytearray()
        self._buffer_taken = asyncio.Event()
        self._receive_lock = asyncio.Lock()
        self._cached_body: bytes | None = None
        self._eof: bool = False
        self._truncated: bool = False
        self._stream_started: bool = False

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def set_limit(self, max_bytes: int) -> None:
        """Adjust the active streaming byte cap and validate declared/consumed bytes."""
        self._max_bytes = max_bytes
        self.check_content_length()
        self._check_size(self._bytes_read)

    def check_content_length(self) -> None:
        """Reject upfront when a declared Content-Length exceeds max_bytes."""
        if self._content_length is not None:
            self._check_size(self._content_length)

    def _check_size(self, size: int) -> None:
        if size > self._max_bytes:
            raise PayloadTooLargeError(
                f"Request body exceeds maximum allowed size of {self._max_bytes} bytes."
            )

    async def _receive_message(self) -> dict[str, Any]:
        try:
            async with asyncio.timeout(self._body_timeout if self._body_timeout > 0 else None):
                return await self._raw_receive()
        except TimeoutError as exc:
            raise RequestTimeoutError("Request body read timed out.") from exc

    async def _fill(self) -> bool:
        """Buffer the next body chunk if the buffer is empty; False once the body has ended."""
        if not self._buffer and not self._eof:
            await self._receive_into_buffer(only_if_empty=True)
        if self._truncated and not self._buffer:
            raise ClientDisconnectedError("Client disconnected before request body completed.")
        return bool(self._buffer) or not self._eof

    async def _receive_into_buffer(self, *, only_if_empty: bool = False) -> None:
        async with self._receive_lock:
            if self._eof or (only_if_empty and self._buffer):
                return  # another task received while this one waited for the lock
            self._check_size(self._bytes_read)
            message = await self._receive_message()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                self._eof = self._truncated = True
                self.disconnected.set()
            elif msg_type == "http.request":
                chunk = message.get("body", b"")
                self._eof = not message.get("more_body", False)
                self._bytes_read += len(chunk)
                self._check_size(self._bytes_read)
                self._buffer.extend(chunk)

    def _take_buffer(self) -> bytes:
        taken = bytes(self._buffer)
        self._buffer.clear()
        self._buffer_taken.set()
        return taken

    async def peek(self, limit: int = READ_AHEAD) -> bytes:
        """Peek up to limit bytes from the body without discarding bytes for later consumers.

        Only the bytes read count against the size cap: a route may still raise it, so a large
        declared Content-Length is not refused here.
        """
        if limit <= 0:
            return b""
        if self._cached_body is not None:
            return self._cached_body[:limit]
        if self._stream_started:
            return b""
        while not self._eof and len(self._buffer) < limit:
            await self._receive_into_buffer()
        if self._truncated:
            raise ClientDisconnectedError("Client disconnected before request body completed.")
        return bytes(self._buffer[:limit])

    async def read_all(self) -> bytes:
        """Read and cache the full bounded request body."""
        if self._cached_body is None:
            self._cached_body = b"".join([chunk async for chunk in self.iter_chunks()])
        return self._cached_body

    async def iter_chunks(self) -> AsyncGenerator[bytes]:
        """Yield request body chunks losslessly for streaming parsers."""
        if self._cached_body is not None:
            if self._cached_body:
                yield self._cached_body
            return
        if self._stream_started:
            raise RuntimeError("Request body stream has already been consumed.")
        self.check_content_length()
        self._stream_started = True
        while await self._fill():
            if self._buffer:
                yield self._take_buffer()

    async def watch_disconnect(self) -> None:
        """Set ``disconnected`` when the client goes away, while the response is streaming.

        Body chunks that arrive meanwhile stay in the buffer for a handler that still reads the
        request. When the buffer is full, this waits until the handler reads on.
        """
        try:
            while not self._eof:
                if len(self._buffer) >= READ_AHEAD:
                    self._buffer_taken.clear()
                    await self._buffer_taken.wait()
                else:
                    await self._receive_into_buffer()
        except (PayloadTooLargeError, RequestTimeoutError):
            return  # the handler gets the same error if it reads on
        if self.disconnected.is_set():
            return
        try:
            message = await self._raw_receive()
        except Exception:
            self.disconnected.set()
            return
        if message.get("type") == "http.disconnect":
            self.disconnected.set()
