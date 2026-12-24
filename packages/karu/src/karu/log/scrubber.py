"""Secret scrubbing structlog processor for Karu loggers."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, MutableMapping
from functools import lru_cache
from typing import Any

from karu._internal.json import is_secret_type
from karu._internal.password_fields import PASSWORD_FIELDS, spelling

REDACTED = "[REDACTED]"
_MAX_DEPTH = 16

SECRET_KEYS: frozenset[str] = PASSWORD_FIELDS | frozenset(
    {
        "api_key",
        "apikey",
        "app_key",
        "app_previous_keys",
        "authorization",
        "client_secret",
        "cookie",
        "credentials",
        "csrf_token",
        "database_url",
        "db_url",
        "private_key",
        "proxy_authorization",
        "redis_url",
        "remember_token",
        "secret",
        "set_cookie",
        "token",
        "access_token",
        "refresh_token",
        "x_api_key",
        "x_auth_token",
        "x_csrf_token",
    }
)

_SECRET_SPELLINGS = frozenset(map(spelling, SECRET_KEYS))

_QUERY_SECRET_KEYS: frozenset[str] = PASSWORD_FIELDS | {
    "access_token",
    "api_key",
    "secret",
    "token",
}
_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/\s:@?#]*):([^/\s@?#]+)@")
_INLINE_BEARER_RE = re.compile(r"\b(Bearer)\s+([A-Za-z0-9._~+/=-]+)", re.IGNORECASE)
_INLINE_BASIC_RE = re.compile(
    r"\b((?i:Basic))\s+"
    r"(?=[A-Za-z0-9+/=_-]*(?:[0-9+/=_-]|[a-z][A-Z]|[A-Z]{2,}[a-z]|[A-Z][a-z]+[A-Z]))"
    r"([A-Za-z0-9+/=_-]{4,})"
)

__all__ = [
    "REDACTED",
    "SECRET_KEYS",
    "is_refused_secret",
    "is_secret_key",
    "make_scrub_processor",
    "scrub_processor",
    "scrub_value",
]


def _normalize_key(key: str) -> str:
    return key.strip().lower().replace("-", "_")


def _normalize_extra_keys(extra_secret_keys: Collection[str]) -> frozenset[str]:
    if not extra_secret_keys:
        return frozenset()
    return frozenset(_normalize_key(k) for k in extra_secret_keys if k and k.strip())


def _compile_query_secret_re(extra_keys: frozenset[str]) -> re.Pattern[str]:
    merged = sorted({*_QUERY_SECRET_KEYS, *extra_keys}, key=len, reverse=True)
    keys_pattern = "|".join(re.escape(k).replace("_", "[-_]?") for k in merged)
    return re.compile(rf"([?&])({keys_pattern})=([^&#\s'\"]+)", re.IGNORECASE)


_DEFAULT_QUERY_SECRET_RE = _compile_query_secret_re(frozenset())


def _scrub_string(value: str, query_re: re.Pattern[str]) -> str:
    cleaned = _URL_USERINFO_RE.sub(rf"\1\2:{REDACTED}@", value)
    cleaned = _INLINE_BEARER_RE.sub(rf"\1 {REDACTED}", cleaned)
    cleaned = _INLINE_BASIC_RE.sub(rf"\1 {REDACTED}", cleaned)
    return query_re.sub(rf"\1\2={REDACTED}", cleaned)


def is_secret_key(key: str, *, extra_secret_keys: Collection[str] = ()) -> bool:
    """Return True when key matches a known sensitive field name (case-insensitive)."""
    return _is_secret(key, _normalize_extra_keys(extra_secret_keys))


@lru_cache(maxsize=16)
def _spellings(keys: frozenset[str]) -> frozenset[str]:
    return frozenset(map(spelling, keys))


def _is_secret(key: str, extra_keys: frozenset[str]) -> bool:
    name = spelling(key.strip())
    return name in _SECRET_SPELLINGS or name in _spellings(extra_keys)


def is_refused_secret(value: Any) -> bool:
    """Return True for SecretStr, JsonSecretRefusal, or Hidden wrappers."""
    return is_secret_type(type(value))


def _scrub_recursive(
    value: Any,
    *,
    key: str | None,
    extra_keys: frozenset[str],
    query_re: re.Pattern[str],
    depth: int,
) -> Any:
    if key is not None and _is_secret(key, extra_keys):
        return REDACTED
    if is_refused_secret(value):
        return REDACTED
    if depth >= _MAX_DEPTH:
        return "[REDACTED:MAX_DEPTH]"
    if isinstance(value, str):
        return _scrub_string(value, query_re)
    if isinstance(value, Mapping):
        return {
            k: _scrub_recursive(
                v, key=str(k), extra_keys=extra_keys, query_re=query_re, depth=depth + 1
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        items = [
            _scrub_recursive(
                item, key=None, extra_keys=extra_keys, query_re=query_re, depth=depth + 1
            )
            for item in value
        ]
        return tuple(items) if isinstance(value, tuple) else items
    return value


def scrub_value(
    value: Any,
    *,
    key: str | None = None,
    extra_secret_keys: Collection[str] = (),
    _depth: int = 0,
) -> Any:
    """Recursively redact sensitive keys, inline credentials, and secret wrappers."""
    extra_keys = _normalize_extra_keys(extra_secret_keys)
    query_re = _compile_query_secret_re(extra_keys) if extra_keys else _DEFAULT_QUERY_SECRET_RE
    return _scrub_recursive(value, key=key, extra_keys=extra_keys, query_re=query_re, depth=_depth)


def make_scrub_processor(
    extra_secret_keys: Collection[str] = (),
) -> Callable[[Any, str, MutableMapping[str, Any]], MutableMapping[str, Any]]:
    """Build a structlog processor scrubbing default and extra secret keys without global state."""
    extra_keys = _normalize_extra_keys(extra_secret_keys)
    if not extra_keys:
        return scrub_processor
    query_re = _compile_query_secret_re(extra_keys)

    def _processor(
        logger: Any,
        method_name: str,
        event_dict: MutableMapping[str, Any],
    ) -> MutableMapping[str, Any]:
        del logger, method_name
        for key in list(event_dict.keys()):
            event_dict[key] = _scrub_recursive(
                event_dict[key], key=str(key), extra_keys=extra_keys, query_re=query_re, depth=0
            )
        return event_dict

    return _processor


def scrub_processor(
    logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
    *,
    extra_secret_keys: Collection[str] = (),
) -> MutableMapping[str, Any]:
    """Structlog processor redacting secret keys, inline credentials, and secret wrappers."""
    del logger, method_name
    extra_keys = _normalize_extra_keys(extra_secret_keys)
    query_re = _compile_query_secret_re(extra_keys) if extra_keys else _DEFAULT_QUERY_SECRET_RE
    for key in list(event_dict.keys()):
        event_dict[key] = _scrub_recursive(
            event_dict[key], key=str(key), extra_keys=extra_keys, query_re=query_re, depth=0
        )
    return event_dict
