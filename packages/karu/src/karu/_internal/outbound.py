"""Shared helpers for outbound HTTP integrations (secret unwrapping, URL checks, clients)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from karu._internal.json import SecretStr
from karu.httpclient.client import Client

__all__ = [
    "outbound_http_client",
    "unwrap_secret",
    "validate_https_url",
]


def unwrap_secret(value: str | SecretStr | None) -> str:
    """Return the plain string value for a ``str``, ``SecretStr``, or ``None``."""
    if value is None:
        return ""
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return str(value)


def validate_https_url(url: str, *, label: str, allow_http: bool = False) -> str:
    """Validate an absolute ``https://`` endpoint URL with a non-empty host.

    When ``allow_http`` is ``True``, ``http://`` is also accepted (for local test servers).
    """
    cleaned = url.strip()
    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if (scheme != "https" and not (allow_http and scheme == "http")) or not parsed.netloc:
        raise ValueError(f"{label} requires an https:// endpoint with a host (got {url!r}).")
    return cleaned


@asynccontextmanager
async def outbound_http_client(
    http_client: Client | None,
    *,
    timeout: float,
) -> AsyncGenerator[Client, None]:
    """Yield a borrowed ``Client`` or create and close an ephemeral one."""
    if http_client is not None:
        yield http_client
        return
    client = Client().timeout(timeout)
    try:
        yield client
    finally:
        await client.close()
