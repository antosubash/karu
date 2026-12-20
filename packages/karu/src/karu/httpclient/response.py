"""Immutable wrapper around httpx.Response with ergonomic status and body helpers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Self

import httpx

from karu.httpclient.errors import HttpClientError

__all__ = ["HttpResponse"]


class HttpResponse:
    """Ergonomic wrapper over an ``httpx.Response``."""

    __slots__ = ("_raw",)

    def __init__(self, raw: httpx.Response) -> None:
        self._raw = raw

    @property
    def raw(self) -> httpx.Response:
        """Return the underlying ``httpx.Response``."""
        return self._raw

    @property
    def status(self) -> int:
        """HTTP numeric status code."""
        return self._raw.status_code

    @property
    def status_code(self) -> int:
        """Alias for ``status`` (HTTP numeric status code)."""
        return self._raw.status_code

    @property
    def ok(self) -> bool:
        """True when the status code is 2xx."""
        return 200 <= self._raw.status_code < 300

    @property
    def successful(self) -> bool:
        """Alias for ``ok`` (2xx status code)."""
        return self.ok

    @property
    def failed(self) -> bool:
        """True when the status code is not 2xx."""
        return not self.ok

    @property
    def client_error(self) -> bool:
        """True when the status code is 4xx."""
        return 400 <= self._raw.status_code < 500

    @property
    def server_error(self) -> bool:
        """True when the status code is 5xx."""
        return 500 <= self._raw.status_code < 600

    @property
    def headers(self) -> httpx.Headers:
        """Response headers."""
        return self._raw.headers

    @property
    def body(self) -> bytes:
        """Raw response body bytes."""
        return self._raw.content

    @property
    def text(self) -> str:
        """Decoded response body text."""
        return self._raw.text

    def header(self, name: str, default: str = "") -> str:
        """Return a single response header value (case-insensitive) or ``default``."""
        return self._raw.headers.get(name, default)

    def json(self) -> Any:
        """Parse and return the response body as JSON."""
        return self._raw.json()

    async def aread(self) -> bytes:
        """Read and buffer the full response body asynchronously."""
        return await self._raw.aread()

    async def aiter_bytes(self, chunk_size: int | None = None) -> AsyncIterator[bytes]:
        """Stream decoded response body chunks asynchronously."""
        async for chunk in self._raw.aiter_bytes(chunk_size=chunk_size):
            yield chunk

    def ensure_successful(self) -> Self:
        """Raise ``HttpClientError`` if the response is not 2xx, else return ``self``."""
        if not self.successful:
            raise HttpClientError(self)
        return self
