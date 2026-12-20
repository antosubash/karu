"""Async Inertia SSR HTTP client with <title> deduplication and safe fallback."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from karu._internal.json import decode_json, encode_json

__all__ = ["SSRClient", "SSRResponse"]

_logger = logging.getLogger("karu.inertia.ssr")
_APP_ROOT_RE = re.compile(r'<div\b[^>]*\bid=(["\'])app\1', re.IGNORECASE)


def _active_http_fake() -> Any:
    mod = sys.modules.get("karu.testing.httpclient")
    return mod.current_http_fake() if mod is not None else None


@dataclass(frozen=True, slots=True)
class SSRResponse:
    """Rendered head tags and HTML body returned by an Inertia SSR server."""

    head: tuple[str, ...]
    body: str

    @property
    def has_title(self) -> bool:
        """Return True when the SSR head includes a <title> tag."""
        return any("<title" in tag.lower() for tag in self.head)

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
        self._logger = logger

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
            body_bytes = encode_json(dict(page_dict))
            transport = self._transport
            if transport is None:
                fake = _active_http_fake()
                if fake is not None:
                    transport = fake.transport()
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=transport,
                follow_redirects=False,
            ) as client:
                resp = await client.post(
                    self._url,
                    content=body_bytes,
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                )
        except (httpx.HTTPError, OSError, ValueError, TypeError) as exc:
            self._warn(f"SSR request failed for {self._url}: {exc}", error=str(exc))
            return None

        if resp.status_code != 200:
            self._warn(
                f"SSR endpoint returned HTTP {resp.status_code} for {self._url}.",
                status=resp.status_code,
            )
            return None

        try:
            data = decode_json(resp.content)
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
