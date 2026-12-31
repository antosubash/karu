"""Secret scrubbing, SQL normalization, and payload size capping for ``karu-monitor``."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Mapping
from typing import Any

from karu import current_app
from karu.log import REDACTED, scrub_value
from karu.web import scrub_headers

__all__ = [
    "extra_secret_keys",
    "family_hash_of",
    "is_monitor_sql",
    "normalize_sql",
    "sanitize_text",
    "scrub_content",
    "scrub_headers_for_monitor",
]

_WS_RE = re.compile(r"\s+")
_SINGLE_QUOTED_RE = re.compile(r"'(?:''|[^'])*'")
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_IN_LIST_RE = re.compile(r"\bIN\s*\(\s*\?(?:\s*,\s*\?)*\s*\)", re.IGNORECASE)
_MONITOR_TABLE_RE = re.compile(r"\bmonitor_(?:entries|entry_tags|aggregates)\b", re.IGNORECASE)
_TRUNCATION_SUFFIX = " … (truncated)"


def extra_secret_keys() -> tuple[str, ...]:
    """Return the active App's configured ``log_secret_keys``, if any."""
    app = current_app()
    if app is None:
        return ()
    return tuple(getattr(app.options, "log_secret_keys", ()) or ())


def is_monitor_sql(sql: str) -> bool:
    """Return True when ``sql`` targets ``karu-monitor``'s own tables."""
    return _MONITOR_TABLE_RE.search(sql) is not None


def normalize_sql(sql: str) -> str:
    """Normalize literals and whitespace so structurally identical queries share a hash."""
    collapsed = _WS_RE.sub(" ", sql.strip())
    no_strings = _SINGLE_QUOTED_RE.sub("?", collapsed)
    no_numbers = _NUMBER_RE.sub("?", no_strings)
    return _IN_LIST_RE.sub("IN (?)", no_numbers)


def family_hash_of(*parts: str) -> str:
    """Return a stable 64-char SHA-256 hex digest grouping related entries."""
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8", "replace"))
        digest.update(b"\x1f")
    return digest.hexdigest()


def sanitize_text(value: str, *, max_bytes: int = 65536) -> str:
    """Strip NUL bytes, ensure valid UTF-8, and cap encoded size to ``max_bytes``."""
    cleaned = value.replace("\x00", "?").encode("utf-8", "replace").decode("utf-8")
    encoded = cleaned.encode("utf-8")
    if len(encoded) <= max_bytes:
        return cleaned
    budget = max(0, max_bytes - len(_TRUNCATION_SUFFIX.encode("utf-8")))
    truncated = encoded[:budget].decode("utf-8", "ignore")
    return f"{truncated}{_TRUNCATION_SUFFIX}"


def scrub_headers_for_monitor(
    headers: Mapping[str, str],
    *,
    extra_keys: Collection[str] = (),
) -> dict[str, str]:
    """Redact sensitive HTTP headers (Authorization, Cookie, CSRF, custom secret keys)."""
    return dict(scrub_headers(headers, extra_secret_keys=extra_keys or extra_secret_keys()))


def scrub_content(
    value: Any,  # noqa: ANN401 - arbitrary structured payload
    *,
    max_bytes: int = 65536,
    extra_keys: Collection[str] = (),
) -> Any:  # noqa: ANN401
    """Recursively scrub secrets and coerce ``value`` into bounded, JSON-safe data."""
    keys = extra_keys or extra_secret_keys()
    scrubbed = scrub_value(value, extra_secret_keys=keys)
    safe = _to_json_safe(scrubbed, max_str_bytes=max_bytes)
    try:
        raw = json.dumps(safe, ensure_ascii=False, default=str).encode("utf-8")
    except (TypeError, ValueError):
        return {"_error": "unserializable payload"}
    if len(raw) <= max_bytes:
        return safe
    return {
        "_truncated": True,
        "_bytes": len(raw),
        "preview": sanitize_text(raw.decode("utf-8", "replace"), max_bytes=max_bytes),
    }


def _to_json_safe(value: Any, *, max_str_bytes: int, depth: int = 0) -> Any:  # noqa: ANN401
    if depth > 12:
        return REDACTED
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return sanitize_text(value, max_bytes=max_str_bytes)
    if isinstance(value, bytes):
        return sanitize_text(value.decode("utf-8", "replace"), max_bytes=max_str_bytes)
    if isinstance(value, Mapping):
        return {
            sanitize_text(str(k), max_bytes=256): _to_json_safe(
                v, max_str_bytes=max_str_bytes, depth=depth + 1
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_to_json_safe(item, max_str_bytes=max_str_bytes, depth=depth + 1) for item in value]
    return sanitize_text(str(value), max_bytes=max_str_bytes)
