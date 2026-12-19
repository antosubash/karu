"""Secret scrubbing structlog processor for Karu loggers."""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from typing import Any

from karu._internal.json import SecretStr

REDACTED = "[REDACTED]"
_MAX_DEPTH = 16

SECRET_KEYS: frozenset[str] = frozenset(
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
        "current_password",
        "database_url",
        "db_url",
        "new_password",
        "password",
        "password_confirmation",
        "private_key",
        "proxy_authorization",
        "redis_url",
        "remember_token",
        "secret",
        "set_cookie",
        "token",
        "access_token",
        "refresh_token",
        "x_csrf_token",
    }
)

__all__ = [
    "REDACTED",
    "SECRET_KEYS",
    "is_refused_secret",
    "is_secret_key",
    "scrub_processor",
    "scrub_value",
]


def is_secret_key(key: str) -> bool:
    """Return True when key matches a known sensitive field name (case-insensitive)."""
    normalized = key.strip().lower().replace("-", "_")
    return normalized in SECRET_KEYS


def is_refused_secret(value: Any) -> bool:
    """Return True for SecretStr, JsonSecretRefusal, or Hidden wrappers."""
    if isinstance(value, SecretStr):
        return True
    value_type = type(value)
    return bool(
        getattr(value_type, "__karu_refuse_json__", False)
        or getattr(value_type, "__karu_hidden__", False)
    )


def scrub_value(value: Any, *, key: str | None = None, _depth: int = 0) -> Any:
    """Recursively redact sensitive keys and secret/hidden wrapper instances."""
    if key is not None and is_secret_key(key):
        return REDACTED
    if is_refused_secret(value):
        return REDACTED
    if _depth >= _MAX_DEPTH:
        return "[REDACTED:MAX_DEPTH]"
    if isinstance(value, Mapping):
        return {k: scrub_value(v, key=str(k), _depth=_depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_value(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(scrub_value(item, _depth=_depth + 1) for item in value)
    return value


def scrub_processor(
    logger: Any,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Structlog processor redacting secret keys and secret wrappers in event dicts."""
    for key in list(event_dict.keys()):
        event_dict[key] = scrub_value(event_dict[key], key=str(key))
    return event_dict
