"""Shared low-level string utilities (Redis glob escaping, decoding, singularization)."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from karu.strings.inflect import singular

__all__ = [
    "bounded_key",
    "decode_redis_text",
    "escape_redis_glob",
    "lower_text",
    "simple_singularize",
    "validate_sql_identifier",
]

_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_sql_identifier(name: str, *, label: str = "SQL identifier") -> str:
    """Validate an unquoted SQL identifier without importing SQLAlchemy."""
    if not isinstance(name, str) or not _SQL_IDENT_RE.fullmatch(name):
        raise ValueError(f"Invalid {label}: {name!r}.")
    return name


def bounded_key(key: str, limit: int = 255) -> str:
    """Return ``key``, or a prefix plus its SHA-256 when it is too long for a ``limit`` column."""
    if len(key) <= limit:
        return key
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return f"{key[: limit - len(digest) - 1]}:{digest}"


def escape_redis_glob(pattern: str) -> str:
    """Escape Redis glob metacharacters so SCAN/KEYS matches a literal prefix."""
    return (
        pattern.replace("\\", "\\\\")
        .replace("*", "\\*")
        .replace("?", "\\?")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def decode_redis_text(raw: Any) -> str:
    """Decode bytes returned by a Redis client as UTF-8, or return str(raw)."""
    if isinstance(raw, bytes):
        return raw.decode("utf-8")
    return raw if isinstance(raw, str) else str(raw)


def simple_singularize(word: str, *, normalize_segment: bool = False) -> str:
    """Convert a simple plural English word or route segment to its singular form."""
    cleaned = word.strip().replace("-", "_") if normalize_segment else word
    min_len = 2 if normalize_segment else 1
    if len(cleaned) <= min_len:
        return cleaned
    return singular(cleaned)


def lower_text(text: str) -> str:
    """Lowercase ``text`` for a comparison that ignores case.

    ``str.lower()`` writes a Greek sigma at the end of a word in another way than inside one. Both
    become the same letter here, so that a part of a word is found inside it.
    """
    return text.lower().replace(
        "\N{GREEK SMALL LETTER FINAL SIGMA}", "\N{GREEK SMALL LETTER SIGMA}"
    )
