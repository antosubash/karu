"""Shared HTTP conditional request matching and 304 Not Modified builder."""

from __future__ import annotations

from collections.abc import Sequence

from starlette.datastructures import Headers, MutableHeaders

from karu.cookie import Cookie
from karu.web.response import Response

__all__ = [
    "NOT_MODIFIED_HEADERS",
    "build_not_modified_response",
    "if_none_match_hits",
]

NOT_MODIFIED_HEADERS: tuple[str, ...] = (
    "etag",
    "last-modified",
    "cache-control",
    "vary",
    "expires",
)


def _normalize_etag(tag: str) -> str:
    cleaned = tag.strip()
    if cleaned.startswith("W/"):
        cleaned = cleaned[2:].strip()
    return cleaned


def if_none_match_hits(header: str, etag: str) -> bool:
    """Return True when an If-None-Match header matches etag using weak comparison."""
    if not header.strip():
        return False
    target = _normalize_etag(etag)
    for raw in header.split(","):
        candidate = raw.strip()
        if candidate == "*" or _normalize_etag(candidate) == target:
            return True
    return False


def build_not_modified_response(
    headers: Headers | MutableHeaders,
    cookies: Sequence[Cookie] = (),
) -> Response:
    """Build a 304 Not Modified response preserving RFC 9110 caching metadata and cookies."""
    not_mod = Response(status=304)
    for header_name in NOT_MODIFIED_HEADERS:
        for val in headers.getlist(header_name):
            not_mod.headers.append(header_name, val)
    not_mod.cookies = list(cookies)
    return not_mod
