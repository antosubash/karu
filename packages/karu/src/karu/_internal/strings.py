"""Shared low-level string utilities (Redis glob escaping, decoding, singularization)."""

from __future__ import annotations

from typing import Any

__all__ = ["decode_redis_text", "escape_redis_glob", "simple_singularize"]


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
    if cleaned.endswith("ies") and len(cleaned) > 3:
        return cleaned[:-3] + "y"
    min_es_len = 2 if normalize_segment else 4
    if cleaned.endswith(("ses", "xes", "zes", "ches", "shes")) and len(cleaned) > min_es_len:
        return cleaned[:-2]
    if cleaned.endswith("s") and not cleaned.endswith("ss"):
        return cleaned[:-1]
    return cleaned
