"""Async Inertia SSR HTTP client with safe fallback."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx2

from karu import dates
from karu._internal.fakes import resolve_http_transport
from karu._internal.json import decode_json, encode_client_json

__all__ = ["SSRClient", "SSRResponse"]

_logger = logging.getLogger("karu.inertia.ssr")
# After this many requests in a row that never got an answer, pages skip SSR for a while.
_FAILURES_BEFORE_PAUSE = 3
_PAUSE = timedelta(seconds=30)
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
        transport: httpx2.AsyncBaseTransport | None = None,
        logger: Any = None,
    ) -> None:
        self._url = url
        self._timeout = timeout
        self._transport = transport
        self._logger = logger
        self._unanswered = 0
        self._retry_at: datetime | None = None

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

    def _unreachable(self, exc: Exception) -> None:
        # A timeout has no message, so name the error.
        error = f"{type(exc).__name__}: {exc}".removesuffix(": ")
        self._warn(f"SSR request failed for {self._url}: {error}", error=error)
        self._unanswered += 1
        if self._unanswered >= _FAILURES_BEFORE_PAUSE:
            self._retry_at = dates.now() + _PAUSE
            self._warn(
                f"SSR server at {self._url} is not answering. Pages render in the browser, "
                f"and it is tried again in {_PAUSE.total_seconds():.0f}s.",
                error=error,
            )

    async def render(self, page_dict: Mapping[str, Any]) -> SSRResponse | None:
        """Render page_dict via SSR; return None on any network, status, or payload error.

        A server that stops answering is left alone for a while, so that it doesn't delay every
        page by ``timeout``. One request then tries it again.
        """
        if self._retry_at is not None:
            now = dates.now()
            if now < self._retry_at:
                return None
            self._retry_at = now + _PAUSE  # only this request tries; the others still skip
        try:
            body_bytes = encode_client_json(dict(page_dict))
            transport = resolve_http_transport(self._transport)
            async with httpx2.AsyncClient(
                timeout=self._timeout,
                transport=transport,
                follow_redirects=False,
            ) as client:
                resp = await client.post(
                    self._url,
                    content=body_bytes,
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                )
        except (httpx2.TransportError, OSError) as exc:
            self._unreachable(exc)
            return None
        except (httpx2.HTTPError, ValueError, TypeError) as exc:
            self._warn(f"SSR request failed for {self._url}: {exc}", error=str(exc))
            return None

        self._unanswered, self._retry_at = 0, None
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
