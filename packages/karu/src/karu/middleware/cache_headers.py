"""Cache-Control and SHA-256 ETag / 304 Not Modified response middleware."""

from __future__ import annotations

import hashlib

from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["CacheHeaders", "if_none_match_hits"]


def _normalize_etag(tag: str) -> str:
    cleaned = tag.strip()
    if cleaned.startswith("W/"):
        cleaned = cleaned[2:].strip()
    return cleaned


def if_none_match_hits(header: str, etag: str) -> bool:
    if not header.strip():
        return False
    target = _normalize_etag(etag)
    for raw in header.split(","):
        candidate = raw.strip()
        if candidate == "*":
            return True
        if _normalize_etag(candidate) == target:
            return True
    return False


class CacheHeaders:
    """Attach Cache-Control and ETag headers, responding 304 on matching If-None-Match."""

    def __init__(
        self,
        *,
        cache_control: str = "",
        etag: bool = False,
    ) -> None:
        self._cache_control = cache_control
        self._etag = etag

    async def handle(self, r: Request, next: Next) -> Response:
        resp = await next(r)
        if self._cache_control and "cache-control" not in resp.headers:
            resp = resp.with_header("Cache-Control", self._cache_control)

        if (
            self._etag
            and r.method in ("GET", "HEAD")
            and resp.status == 200
            and resp.stream_factory is None
            and resp.file_path is None
        ):
            etag_val = resp.headers.get("etag", "")
            if not etag_val:
                digest = hashlib.sha256(resp.body).hexdigest()[:32]
                etag_val = f'"{digest}"'
                resp = resp.with_header("ETag", etag_val)
            if if_none_match_hits(r.headers.get("if-none-match", ""), etag_val):
                not_modified = Response(status=304)
                for header_name in ("etag", "cache-control", "vary", "expires"):
                    if header_name in resp.headers:
                        for val in resp.headers.getlist(header_name):
                            not_modified.headers.append(header_name, val)
                not_modified.cookies = list(resp.cookies)
                return not_modified
        return resp
