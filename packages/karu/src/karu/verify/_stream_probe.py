"""Bounded streaming probe helpers for ``karu.verify`` (SSE-safe, never buffers to EOF)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from karu.verify.static import SKIP_URIS
from karu.web.form import match_path_patterns

if TYPE_CHECKING:
    from karu.testing.client import TestClient

__all__ = [
    "DEFAULT_PROBE_TIMEOUT",
    "ProbeResponse",
    "is_skipped_uri",
    "probe_status",
    "probe_stream_request",
]

DEFAULT_PROBE_TIMEOUT = 5.0
_SSE_FIRST_CHUNK_TIMEOUT = 0.25


@dataclass(frozen=True, slots=True)
class ProbeResponse:
    """Outcome of a single bounded streaming probe request."""

    status_code: int
    content_type: str
    text: str = ""
    is_sse: bool = False
    timed_out: bool = False


def is_skipped_uri(uri: str, skip_uris: tuple[str, ...]) -> bool:
    """Return True when ``uri`` matches a built-in or user-configured skip pattern."""
    if uri in SKIP_URIS:
        return True
    if not skip_uris:
        return False
    path = urlparse(uri).path or "/"
    return uri in skip_uris or match_path_patterns(path, skip_uris)


async def probe_stream_request(
    client: TestClient,
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = DEFAULT_PROBE_TIMEOUT,
) -> ProbeResponse:
    """Probe a route via streaming with a bounded timeout; never buffer SSE streams to EOF."""
    kwargs: dict[str, Any] = {}
    if headers is not None:
        kwargs["headers"] = headers
    try:
        async with asyncio.timeout(timeout):
            async with client.stream(
                method,
                url,
                close_timeout=min(timeout, 1.0),
                **kwargs,
            ) as resp:
                ctype = resp.headers.get("content-type", "")
                if ctype.split(";", 1)[0].strip().lower() == "text/event-stream":
                    # Read at most one chunk within a short window without failing on idle
                    # keepalive streams, then close cleanly so the handler disconnects.
                    chunks = resp.aiter_bytes()
                    try:
                        with contextlib.suppress(TimeoutError, StopAsyncIteration):
                            async with asyncio.timeout(min(timeout, _SSE_FIRST_CHUNK_TIMEOUT)):
                                await anext(chunks)
                    finally:
                        aclose = getattr(chunks, "aclose", None)
                        if callable(aclose):
                            await aclose()
                    return ProbeResponse(
                        status_code=resp.status_code,
                        content_type=ctype,
                        is_sse=True,
                    )
                await resp.aread()
                return ProbeResponse(
                    status_code=resp.status_code,
                    content_type=ctype,
                    text=resp.text if "text/html" in ctype.lower() else "",
                )
    except TimeoutError:
        return ProbeResponse(status_code=0, content_type="", timed_out=True)


async def probe_status(
    client: TestClient,
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
) -> tuple[int, bool]:
    """Return ``(status_code, timed_out)`` using streaming for GET routes."""
    if method == "GET":
        resp = await probe_stream_request(client, method, url, headers=headers)
        return resp.status_code, resp.timed_out
    kwargs: dict[str, Any] = {"headers": headers} if headers is not None else {}
    full = await client.request(method, url, **kwargs)
    return full.status_code, False
