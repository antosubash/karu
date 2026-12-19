"""Case conversion, slugging, masking, truncation, and wildcard helpers."""

from __future__ import annotations

import re
import unicodedata

from karu._internal.hostpattern import matches_wildcard

_WORD_BOUNDARY_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|[^A-Za-z0-9]|$)|[A-Z]?[a-z]+|\d+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

__all__ = [
    "camel",
    "is_match",
    "kebab",
    "limit",
    "mask",
    "resembles",
    "slug",
    "snake",
    "squish",
    "studly",
]


def _words(value: str) -> list[str]:
    return _WORD_BOUNDARY_RE.findall(value)


def snake(value: str, delimiter: str = "_") -> str:
    """Convert value to snake_case (or custom delimiter)."""
    parts = [w.lower() for w in _words(value)]
    return delimiter.join(parts)


def kebab(value: str) -> str:
    """Convert value to kebab-case."""
    return snake(value, delimiter="-")


def camel(value: str) -> str:
    """Convert value to camelCase."""
    parts = _words(value)
    if not parts:
        return ""
    head = parts[0].lower()
    tail = "".join(w.capitalize() for w in parts[1:])
    return head + tail


def studly(value: str) -> str:
    """Convert value to StudlyCase (PascalCase)."""
    return "".join(w.capitalize() for w in _words(value))


def slug(value: str, separator: str = "-") -> str:
    """Convert value to an ASCII URL-safe slug."""
    normalized = unicodedata.normalize("NFKD", value)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    collapsed = _NON_ALNUM_RE.sub(separator, ascii_only)
    return collapsed.strip(separator)


def squish(value: str) -> str:
    """Trim outer whitespace and collapse internal runs to single spaces."""
    return " ".join(value.split())


def mask(value: str, character: str = "*", index: int = 0, length: int | None = None) -> str:
    """Mask a slice of value with character, supporting negative start indexes."""
    if not value or not character:
        return value
    size = len(value)
    start = size + index if index < 0 else index
    if start < 0:
        start = 0
    if start >= size:
        return value
    if length is None:
        end = size
    elif length <= 0:
        return value
    else:
        end = min(start + length, size)
    fill = character[0]
    return value[:start] + (fill * (end - start)) + value[end:]


def limit(value: str, max_length: int = 100, end: str = "...") -> str:
    """Truncate value to max_length characters, appending end when shortened."""
    if len(value) <= max_length:
        return value
    return value[: max(max_length, 0)] + end


def resembles(value: str, pattern: str) -> bool:
    """Return True when value matches wildcard pattern ('*' matches any sequence)."""
    return matches_wildcard(value, pattern)


def is_match(value: str, pattern: str) -> bool:
    """Alias for resembles(): match value against a wildcard pattern."""
    return matches_wildcard(value, pattern)
