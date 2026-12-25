"""Exceptions raised by the Karu outbound HTTP client."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from karu._internal.errors import KaruError

__all__ = [
    "BlockedAddressError",
    "HttpClientError",
    "HttpConnectionError",
    "HttpRetryWarning",
]


def request_target(method: str, url: str) -> str:
    """Name a request in an error. The path and query stay out: they can have secrets in them."""
    return f"{method.upper()} {urlsplit(url).netloc.rpartition('@')[2]}"


def _asked_for(response: Any) -> str:
    try:
        request = response.raw.request
        return f" ({request_target(request.method, str(request.url))})"
    except (AttributeError, RuntimeError):  # a response that no request belongs to
        return ""


class HttpClientError(KaruError):
    """Raised when an outbound HTTP response indicates an error status."""

    def __init__(self, response: Any, message: str | None = None) -> None:
        self.response = response
        if message is None:
            status = getattr(response, "status", "unknown")
            message = f"HTTP request failed with status {status}{_asked_for(response)}."
        super().__init__(message)


class HttpConnectionError(KaruError):
    """Raised when an outbound HTTP request fails due to a transport or network error."""


class BlockedAddressError(HttpConnectionError):
    """A ``public_only()`` client refused an address. Sending again won't help."""

    def __init__(self, host: str, address: str | None) -> None:
        self.host = host
        self.address = address
        """The refused address, for logs; ``None`` for a unix socket."""
        # The message leaves the address out: it could tell a caller about the network.
        super().__init__(f"{host} is not a public address.")


class HttpRetryWarning(UserWarning):
    """``retry()`` was asked for, but a ``POST`` or ``PATCH`` is only sent once."""
