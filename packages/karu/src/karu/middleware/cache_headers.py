"""Cache-Control and SHA-256 ETag / 304 Not Modified response middleware."""

from __future__ import annotations

import hashlib

from karu.middleware.base import Next
from karu.web.conditional import build_not_modified_response, if_none_match_hits
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["CacheHeaders", "if_none_match_hits"]


_CACHEABLE_STATUSES = frozenset({200, 203, 206, 304})


class CacheHeaders:
    """Attach Cache-Control and ETag headers, responding 304 on matching If-None-Match.

    A ``cache_control`` that allows storing is only added to successful GET and HEAD responses, so
    redirects and errors are never cached. ``no-store`` and ``no-cache`` go on every response.
    """

    def __init__(
        self,
        *,
        cache_control: str = "",
        etag: bool = False,
    ) -> None:
        self._cache_control = cache_control
        self._etag = etag
        lowered = cache_control.lower()
        self._forbids_reuse = "no-store" in lowered or "no-cache" in lowered

    async def handle(self, request: Request, next: Next) -> Response:
        resp = await next(request)
        is_read = request.method in ("GET", "HEAD")
        applies = self._forbids_reuse or (is_read and resp.status in _CACHEABLE_STATUSES)
        if self._cache_control and applies and "cache-control" not in resp.headers:
            resp = resp.with_header("Cache-Control", self._cache_control)

        if (
            self._etag
            and is_read
            and resp.status == 200
            and resp.stream_factory is None
            and resp.file_path is None
        ):
            etag_val = resp.headers.get("etag", "")
            if not etag_val:
                digest = hashlib.sha256(resp.body).hexdigest()[:32]
                etag_val = f'"{digest}"'
                resp = resp.with_header("ETag", etag_val)
            if if_none_match_hits(request.headers.getlist("if-none-match"), etag_val):
                return build_not_modified_response(resp.headers, resp.cookies)
        return resp
