"""Shared HTTP conditional request matching and 304 Not Modified builder."""

from __future__ import annotations

from collections.abc import Sequence

from starlette.datastructures import Headers, MutableHeaders

from karu.cookie import Cookie
from karu.web.response import Response

__all__ = [
    "NOT_MODIFIED_HEADERS",
    "build_not_modified_response",
    "cache_directives",
    "if_none_match_hits",
]

NOT_MODIFIED_HEADERS: tuple[str, ...] = (
    "etag",
    "last-modified",
    "cache-control",
    "content-location",
    "date",
    "vary",
    "expires",
    "set-cookie",
)


def cache_directives(value: str) -> dict[str, str]:
    """Parse a ``Cache-Control`` value into lowercase directive names and their raw arguments."""
    pairs = (part.partition("=") for part in _split_quoted_list(value))
    return {name.strip().lower(): arg.strip() for name, _, arg in pairs}


def _normalize_etag(tag: str) -> str:
    cleaned = tag.strip()
    if cleaned.startswith("W/"):
        cleaned = cleaned[2:].strip()
    return cleaned


def _split_quoted_list(raw: str) -> list[str]:
    """Split a header on the commas outside double quotes."""
    items: list[str] = []
    start = 0
    in_quotes = False
    for idx, ch in enumerate(raw):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == "," and not in_quotes:
            part = raw[start:idx].strip()
            if part:
                items.append(part)
            start = idx + 1
    tail = raw[start:].strip()
    if tail:
        items.append(tail)
    return items


def if_none_match_hits(header: str | Sequence[str], etag: str) -> bool:
    """Return True when any If-None-Match field matches etag using weak comparison."""
    values = (header,) if isinstance(header, str) else header
    target = _normalize_etag(etag)
    for raw in values:
        if not raw.strip():
            continue
        for candidate in _split_quoted_list(raw):
            if candidate == "*" or (target and _normalize_etag(candidate) == target):
                return True
    return False


def build_not_modified_response(
    headers: Headers | MutableHeaders,
    cookies: Sequence[Cookie] = (),
) -> Response:
    """Build a 304 Not Modified response preserving RFC 9110 metadata and cookies."""
    not_mod = Response(status=304)
    allowed = frozenset(NOT_MODIFIED_HEADERS)
    for k_bytes, v_bytes in headers.raw:
        k_low = k_bytes.decode("latin-1").lower()
        if k_low in allowed:
            not_mod.headers.append(k_low, v_bytes.decode("latin-1"))
    not_mod.cookies = list(cookies)
    return not_mod
