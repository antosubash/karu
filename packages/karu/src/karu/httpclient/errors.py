"""Exceptions raised by the Karu outbound HTTP client."""

from __future__ import annotations

from typing import Any

from karu._internal.errors import KaruError

__all__ = ["HttpClientError", "HttpConnectionError"]


class HttpClientError(KaruError):
    """Raised when an outbound HTTP response indicates an error status."""

    def __init__(self, response: Any, message: str | None = None) -> None:
        self.response = response
        if message is None:
            status = getattr(response, "status", "unknown")
            message = f"HTTP request failed with status {status}."
        super().__init__(message)


class HttpConnectionError(KaruError):
    """Raised when an outbound HTTP request fails due to a transport or network error."""
