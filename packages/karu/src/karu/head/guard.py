"""Validation guards rejecting XSS schemes, CRLF injection, and control bytes in <head>."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

__all__ = ["guard_head", "guard_text", "guard_url"]

_TEXT_CTRL_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
_URL_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_HEAD_CTRL_RE = re.compile(r"[\x00\r\n]")
_ALLOWED_URL_SCHEMES = frozenset({"http", "https"})


def guard_text(value: str) -> str:
    """Validate text destined for <title> or meta content attributes."""
    if not isinstance(value, str):
        raise TypeError(f"Expected str, got {type(value).__name__}.")
    if _TEXT_CTRL_RE.search(value) is not None:
        raise ValueError("Head text must not contain null bytes, CRLF, or control characters.")
    return value.strip()


def guard_url(url: str) -> str:
    """Validate URLs destined for <link href>, og:url, og:image, and similar head tags.

    Allows absolute http:// and https:// URLs, single-slash relative paths (/...),
    and safe relative references. Rejects javascript:, vbscript:, data:, file:,
    protocol-relative // URLs, backslashes, CRLF, null bytes, and control characters.
    """
    if not isinstance(url, str):
        raise TypeError(f"Expected str, got {type(url).__name__}.")
    if _URL_CTRL_RE.search(url) is not None:
        raise ValueError("Head URL must not contain null bytes, CRLF, or control characters.")
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("Head URL must not be empty.")
    if "\\" in cleaned:
        raise ValueError(f"Head URL must not contain backslashes: {cleaned!r}.")
    if cleaned.startswith("//"):
        raise ValueError(f"Protocol-relative URLs are not allowed in head: {cleaned!r}.")

    head_part = re.split(r"[/?#]", cleaned, maxsplit=1)[0]
    if ":" in head_part:
        parsed = urlsplit(cleaned)
        scheme = parsed.scheme.lower()
        if scheme not in _ALLOWED_URL_SCHEMES or not parsed.netloc:
            raise ValueError(f"Disallowed URL scheme in head URL: {cleaned!r}.")
    return cleaned


def guard_head(attr_or_tag: str) -> str:
    """Reject null bytes and CRLF characters in raw head attribute names or values."""
    if not isinstance(attr_or_tag, str):
        raise TypeError(f"Expected str, got {type(attr_or_tag).__name__}.")
    if _HEAD_CTRL_RE.search(attr_or_tag) is not None:
        raise ValueError("Head value must not contain null bytes or CRLF characters.")
    return attr_or_tag
