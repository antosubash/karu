"""Async Inertia SSR HTTP client with safe fallback."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from karu._internal.json import encode_json
from karu.httpclient.client import Client
from karu.httpclient.errors import HttpConnectionError

__all__ = ["SSRClient", "SSRResponse"]

_logger = logging.getLogger("karu.inertia.ssr")
# Node closes a connection after 5 idle seconds, so drop it first instead of racing it.
_KEEPALIVE_SECONDS = 2.0
_APP_ROOT_RE = re.compile(r'<div\b[^>]*\bid=(["\'])app\1', re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class SSRResponse:
    """Rendered head tags and HTML body returned by an Inertia SSR server."""

    head: tuple[str, ...]
    body: str

    @property
    def is_full_root(self) -> bool:
        """Return True when SSR body already includes data-page script or app root container."""
        return "data-page=" in self.body.lower() or _APP_ROOT_RE.search(self.body) is not None


class SSRClient:
    """POSTs Inertia page JSON to a configured SSR server with graceful failure fallback."""

    def __init__(
        self,
        url: str,
        *,
        timeout: float = 2.0,
        transport: httpx.AsyncBaseTransport | None = None,
        logger: Any = None,
    ) -> None:
        self._url = url
        self._timeout = timeout
        self._transport = transport
        self._loop: asyncio.AbstractEventLoop | None = None
        self._http = self._new_client()
        self._logger = logger

    def _new_client(self) -> Client:
        return (
            Client()
            .timeout(self._timeout)
            .connect_timeout(self._timeout)
            .keepalive(_KEEPALIVE_SECONDS)
            .with_transport(self._transport)
        )

    def _client(self) -> Client:
        """The client of the running event loop: open connections can't move to another one."""
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._http = self._new_client()
        return self._http

    @property
    def url(self) -> str:
        return self._url

    def _warn(self, message: str, **context: Any) -> None:
        if self._logger is not None and callable(getattr(self._logger, "warning", None)):
            try:
                self._logger.warning("inertia.ssr.fallback", message=message, **context)
                return
            except TypeError:
                self._logger.warning("%s", message)
                return
        _logger.warning("%s", message)

    async def render(self, page_dict: Mapping[str, Any]) -> SSRResponse | None:
        """Render page_dict via SSR; return None on any network, status, or payload error."""
        try:
            resp = await self._client().post(
                self._url,
                content=encode_json(page_dict),
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
        except (HttpConnectionError, httpx.HTTPError, ValueError, TypeError) as exc:
            self._warn(f"SSR request failed for {self._url}: {exc}", error=str(exc))
            return None

        if resp.status != 200:
            self._warn(
                f"SSR endpoint returned HTTP {resp.status} for {self._url}.",
                status=resp.status,
            )
            return None

        try:
            data = resp.json()
        except (ValueError, TypeError) as exc:
            self._warn(f"SSR endpoint returned invalid JSON: {exc}", error=str(exc))
            return None

        if not isinstance(data, Mapping):
            self._warn("SSR endpoint returned non-object JSON payload.")
            return None

        raw_head = data.get("head")
        raw_body = data.get("body")
        if not isinstance(raw_body, str) or not isinstance(raw_head, (list, tuple)):
            self._warn("SSR payload missing string 'body' or list 'head'.")
            return None
        if not all(isinstance(tag, str) for tag in raw_head):
            self._warn("SSR payload 'head' entries must be strings.")
            return None
        return SSRResponse(head=tuple(raw_head), body=raw_body)

    async def close(self) -> None:
        """Close the connections kept open between pages."""
        if self._loop is asyncio.get_running_loop():
            await self._http.close()
