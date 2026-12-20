"""Immutable HTML <head> builder, XSS/CRLF guards, and Schema.org JSON-LD helpers."""

from __future__ import annotations

from karu.head import jsonld
from karu.head.guard import guard_head, guard_text, guard_url
from karu.head.head import (
    Feed,
    Head,
    HeadConfig,
    Icon,
    Image,
    Link,
    Preload,
    ThemeColor,
    apple_touch_icon,
    atom,
    canonical_url,
    error_page,
    rss,
)

__all__ = [
    "Feed",
    "Head",
    "HeadConfig",
    "Icon",
    "Image",
    "Link",
    "Preload",
    "ThemeColor",
    "apple_touch_icon",
    "atom",
    "canonical_url",
    "error_page",
    "guard_head",
    "guard_text",
    "guard_url",
    "jsonld",
    "rss",
]
