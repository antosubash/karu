"""Streaming ASGI request body guard with byte caps, per-chunk timeouts, and peek replay."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from karu._internal.errors import (
    ClientDisconnectedError,
    PayloadTooLargeError,
    RequestTimeoutError,
)

READ_AHEAD = 65536
UNREAD_BODY_TIMEOUT = 60.0  # when the body timeout is off

type ASGIReceive = Callable[[], Awaitable[dict[str, Any]]]

__all__ = ["ASGIReceive", "BoundedReceive", "Limits"]


@dataclass(frozen=True, slots=True)
class Limits:
    """Optional per-route body and upload size limits."""

    body: int | None = None
    uploads: int | None = None
    max_files: int = 1000
    max_fields: int = 1000
    max_values: int = 200_000
    """How many values a JSON body may have, counting those inside lists and objects."""
    max_depth: int = 10
    """How deep ``name[a][b]`` keys may nest."""


class BoundedReceive:
    """Single wrapper around ASGI receive() enforcing size caps, timeouts, and lossless peek.

    Every chunk goes through one buffer, so ``peek()``, the body readers and
    ``watch_disconnect()`` can overlap without losing or reordering body bytes.
    """

    __slots__ = (
        "_body_timeout",
        "_buffer",
        "_buffered",
        "_bytes_read",
        "_cached_body",
        "_content_length",
        "_eof",
        "_max_bytes",
        "_raw_receive",
        "_reader_moved",
        "_receive_lock",
        "_state",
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
    ) -> None:
        self._raw_receive = receive
        self._max_bytes = max_bytes
        self._body_timeout = body_timeout
        self._content_length = content_length
        self.disconnected = asyncio.Event()
        self._bytes_read: int = 0
        self._buffer: list[bytes] = []
        self._buffered: int = 0
        self._reader_moved = asyncio.Event()
        self._receive_lock = asyncio.Lock()
        self._cached_body: bytes | None = None
        self._eof: bool = False
        self._truncated: bool = False
        # "dropped": nobody read the body in time, so its buffered start is gone.
        self._state: Literal["unread", "reading", "done", "dropped"] = "unread"

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def set_limit(self, max_bytes: int) -> None:
        """Adjust the active streaming byte cap and validate declared/consumed bytes."""
        self._max_bytes = max_bytes
        self.check_limit()

    def check_limit(self) -> None:
        """Reject a body whose declared or already received size exceeds max_bytes."""
        self.check_content_length()
        self._check_size(self._bytes_read)

    def check_content_length(self) -> None:
        """Reject upfront when a declared Content-Length exceeds max_bytes."""
        if self._content_length is not None:
            self._check_size(self._content_length)

    def _check_size(self, size: int) -> None:
        if size > self._max_bytes:
            raise PayloadTooLargeError(
                "Request body exceeds maximum allowed size of {size} bytes.",
                values={"size": self._max_bytes},
            )

    async def _receive_message(self, until: int) -> None:
        """Take one ASGI message, unless ``until`` bytes are already buffered."""
        async with self._receive_lock:
            if self._eof or self._buffered >= until:
                return  # another task received while this one waited for the lock
            message = await self._raw_receive()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                self._eof = self._truncated = True
                self.disconnected.set()
            elif msg_type == "http.request":
                self._eof = not message.get("more_body", False)
                if chunk := message.get("body", b""):
                    self._bytes_read += len(chunk)
                    self._buffer.append(chunk)
                    self._buffered += len(chunk)

    async def _receive_until(self, size: int) -> None:
        """Buffer ``size`` bytes, or less when the body ends or goes over the size cap first."""
        while not self._eof and self._buffered < size and self._bytes_read <= self._max_bytes:
            try:
                async with asyncio.timeout(self._body_timeout if self._body_timeout > 0 else None):
                    await self._receive_message(size)
            except TimeoutError as exc:
                raise RequestTimeoutError("Request body read timed out.") from exc

    def _take_buffer(self) -> bytes:
        taken = b"".join(self._buffer)
        self._buffer.clear()
        self._buffered = 0
        self._reader_moved.set()
        return taken

    def _raise_if_truncated(self) -> None:
        if self._truncated:
            raise ClientDisconnectedError("Client disconnected before request body completed.")

    async def peek(self, limit: int = READ_AHEAD) -> bytes:
        """Peek up to limit bytes from the body without discarding bytes for later consumers.

        The size cap only stops the reading here. The matched route may still raise it, and
        ``check_limit()`` or the first real read enforces it.
        """
        if limit <= 0:
            return b""
        if self._cached_body is not None:
            return self._cached_body[:limit]
        if self._state != "unread":
            return b""
        await self._receive_until(limit)
        self._raise_if_truncated()
        return b"".join(self._buffer)[:limit]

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
        if self._state in ("reading", "done"):
            raise RuntimeError("Request body stream has already been consumed.")
        self.check_content_length()
        if self._state == "dropped":
            raise RequestTimeoutError("Request body was not read in time.")
        self._state = "reading"
        try:
            while True:
                await self._receive_until(1)
                self._check_size(self._bytes_read)
                if not self._buffer:
                    self._raise_if_truncated()
                    return
                yield self._take_buffer()
        finally:
            self._state = "done"
            self._reader_moved.set()

    def _drop_unreadable(self) -> None:
        """Empty the buffer once no reader can get at it any more."""
        if self._state in ("done", "dropped") or self._bytes_read > self._max_bytes:
            self._take_buffer()

    async def _wait_for_reader(self) -> None:
        self._reader_moved.clear()
        patience = self._body_timeout if self._body_timeout > 0 else UNREAD_BODY_TIMEOUT
        try:
            async with asyncio.timeout(patience):
                await self._reader_moved.wait()
        except TimeoutError:
            if self._state == "unread":
                self._state = "dropped"
        self._drop_unreadable()

    async def watch_disconnect(self) -> None:
        """Set ``disconnected`` when the client goes away, while the response is streaming.

        Body chunks that arrive meanwhile stay in the buffer for a handler that still reads the
        request, but never much more than ``READ_AHEAD``. When nobody starts to read a longer body
        within the body timeout, it is dropped, because the disconnect only arrives behind it.
        A reader that pauses keeps its bytes, so its disconnect is noticed once it reads on.
        A slow upload is no error here, only for the code that waits for it.
        """
        try:
            while not self._eof:
                if self._buffered >= READ_AHEAD:
                    await self._wait_for_reader()
                    continue
                await self._receive_message(self._buffered + 1)
                self._drop_unreadable()
            if not self._truncated:
                message = await self._raw_receive()
                if message.get("type") == "http.disconnect":
                    self.disconnected.set()
        except Exception:  # the connection is broken
            self.disconnected.set()
