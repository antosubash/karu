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
    """Single wrapper around ASGI receive() enforcing size caps, timeouts, and lossless peek."""

    __slots__ = (
        "_body_timeout",
        "_bytes_read",
        "_cached_body",
        "_content_length",
        "_eof",
        "_max_bytes",
        "_peek_buf",
        "_raw_receive",
        "_stream_started",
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
        self._peek_buf: bytearray = bytearray()
        self._cached_body: bytes | None = None
        self._eof: bool = False
        self._stream_started: bool = False

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def set_limit(self, max_bytes: int) -> None:
        """Adjust the active streaming byte cap and validate declared/consumed bytes."""
        self._max_bytes = max_bytes
        self.check_content_length()
        consumed = max(
            self._bytes_read,
            len(self._peek_buf),
            len(self._cached_body) if self._cached_body is not None else 0,
        )
        if consumed > self._max_bytes:
            raise PayloadTooLargeError(
                f"Request body exceeds maximum allowed size of {self._max_bytes} bytes."
            )

    def check_content_length(self) -> None:
        """Reject upfront when a declared Content-Length exceeds max_bytes."""
        if self._content_length is not None and self._content_length > self._max_bytes:
            raise PayloadTooLargeError(
                f"Request body exceeds maximum allowed size of {self._max_bytes} bytes."
            )

    def _charge(self, size: int) -> None:
        self._bytes_read += size
        if self._bytes_read > self._max_bytes:
            raise PayloadTooLargeError(
                f"Request body exceeds maximum allowed size of {self._max_bytes} bytes."
            )

    async def _receive_chunk(self) -> bytes:
        try:
            if self._body_timeout > 0:
                message = await asyncio.wait_for(
                    self._raw_receive(),
                    timeout=self._body_timeout,
                )
            else:
                message = await self._raw_receive()
        except TimeoutError as exc:
            raise RequestTimeoutError("Request body read timed out.") from exc

        msg_type = message.get("type")
        if msg_type == "http.disconnect":
            self.disconnected.set()
            was_incomplete = not self._eof
            self._eof = True
            if was_incomplete:
                raise ClientDisconnectedError("Client disconnected before request body completed.")
            return b""
        if msg_type != "http.request":
            return b""

        chunk = bytes(message.get("body", b""))
        if chunk:
            self._charge(len(chunk))
        if not message.get("more_body", False):
            self._eof = True
        return chunk

    async def peek(self, limit: int = 65536) -> bytes:
        """Peek up to limit bytes from the body without discarding bytes for later consumers."""
        if limit <= 0:
            return b""
        if self._cached_body is not None:
            return self._cached_body[:limit]
        if self._stream_started:
            return b""
        self.check_content_length()
        while not self._eof and len(self._peek_buf) < limit:
            chunk = await self._receive_chunk()
            if chunk:
                self._peek_buf.extend(chunk)
        return bytes(self._peek_buf[:limit])

    async def read_all(self) -> bytes:
        """Read and cache the full bounded request body."""
        if self._cached_body is not None:
            return self._cached_body
        if self._stream_started:
            raise RuntimeError("Request body stream has already been consumed.")
        self.check_content_length()
        self._stream_started = True
        buf = self._peek_buf
        self._peek_buf = bytearray()
        while not self._eof:
            chunk = await self._receive_chunk()
            if chunk:
                buf.extend(chunk)
        self._cached_body = bytes(buf)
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
        if self._peek_buf:
            replayed = bytes(self._peek_buf)
            self._peek_buf = bytearray()
            yield replayed
        while not self._eof:
            chunk = await self._receive_chunk()
            if chunk:
                yield chunk
