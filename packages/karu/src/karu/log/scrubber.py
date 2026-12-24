"""Secret scrubbing structlog processor for Karu loggers."""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Collection, Mapping, MutableMapping, Set
from datetime import date, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel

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
        "passphrase",
        "passwd",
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
        "x_api_key",
        "x_auth_token",
        "x_csrf_token",
    }
)

# Names built from a known one, such as ``slack_api_token`` or ``s3_secret_access_key``.
_SECRET_KEY_SUFFIXES = (
    "_access_key",
    "_api_key",
    "_password",
    "_private_key",
    "_secret",
    "_secret_key",
    "_token",
)

_QUERY_SECRET_KEYS: tuple[str, ...] = (
    "access_token",
    "api_key",
    "client_secret",
    "id_token",
    "password",
    "refresh_token",
    "secret",
    "token",
)
_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/\s:@?#]*):([^/\s@?#]+)@")
# SQLAlchemy reads a password up to the "@", so it may hold characters that end one elsewhere.
_POSTGRES_USERINFO_RE = re.compile(
    r"(postgres(?:ql)?(?:\+\w+)?://)([^/\s:@]*):([^\s@]+)@", re.IGNORECASE
)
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
    keys_pattern = "|".join(re.escape(k).replace("_", "[-_]") for k in merged)
    return re.compile(rf"([?&])({keys_pattern})=([^&#\s'\"]+)", re.IGNORECASE)


_DEFAULT_QUERY_SECRET_RE = _compile_query_secret_re(frozenset())


def _scrub_string(value: str, query_re: re.Pattern[str]) -> str:
    cleaned = _POSTGRES_USERINFO_RE.sub(rf"\1\2:{REDACTED}@", value)
    cleaned = _URL_USERINFO_RE.sub(rf"\1\2:{REDACTED}@", cleaned)
    cleaned = _INLINE_BEARER_RE.sub(rf"\1 {REDACTED}", cleaned)
    cleaned = _INLINE_BASIC_RE.sub(rf"\1 {REDACTED}", cleaned)
    return query_re.sub(rf"\1\2={REDACTED}", cleaned)


def _names_secret(key: str, extra_keys: frozenset[str]) -> bool:
    name = _normalize_key(key)
    return name in SECRET_KEYS or name in extra_keys or name.endswith(_SECRET_KEY_SUFFIXES)


def is_secret_key(key: str, *, extra_secret_keys: Collection[str] = ()) -> bool:
    """Return True when key names a sensitive field (case-insensitive), as ``*_token`` does."""
    return _names_secret(key, _normalize_extra_keys(extra_secret_keys))


def is_refused_secret(value: Any) -> bool:
    """Return True for SecretStr, JsonSecretRefusal, or Hidden wrappers."""
    if isinstance(value, SecretStr):
        return True
    value_type = type(value)
    return bool(
        getattr(value_type, "__karu_refuse_json__", False)
        or getattr(value_type, "__karu_hidden__", False)
    )


_PLAIN_TYPES = (int, float, date, time, timedelta, Decimal, UUID)
_LOG_KEY_TYPES = (str, int, float, type(None))  # the keys that json.dumps accepts


def _object_fields(value: Any) -> dict[str, Any] | None:
    """The fields of a dataclass or Pydantic model, without those a Karu model hides."""
    if isinstance(value, BaseModel):
        return {name: item for name, item in value.__repr_args__() if name}
    if not dataclasses.is_dataclass(value) or isinstance(value, type):
        return None
    hidden = getattr(value, "_karu_hidden_fields", ())
    return {
        f.name: REDACTED if f.name in hidden else getattr(value, f.name, None)
        for f in dataclasses.fields(value)
        if f.repr
    }


def _scrub_recursive(
    value: Any,
    *,
    key: str | None,
    extra_keys: frozenset[str],
    query_re: re.Pattern[str],
    depth: int,
) -> Any:
    if (key is not None and _names_secret(key, extra_keys)) or is_refused_secret(value):
        return REDACTED
    if value is None or isinstance(value, _PLAIN_TYPES):
        return value
    if depth >= _MAX_DEPTH:
        return "[REDACTED:MAX_DEPTH]"
    if isinstance(value, str):
        return _scrub_string(value, query_re)
    if isinstance(value, Mapping):
        return {
            k if isinstance(k, _LOG_KEY_TYPES) else str(k): _scrub_recursive(
                v, key=str(k), extra_keys=extra_keys, query_re=query_re, depth=depth + 1
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple, Set)):
        items = [
            _scrub_recursive(
                item, key=None, extra_keys=extra_keys, query_re=query_re, depth=depth + 1
            )
            for item in value
        ]
        return tuple(items) if isinstance(value, tuple) else items
    own_form = getattr(type(value), "__structlog__", None)
    fields = own_form(value) if callable(own_form) else _object_fields(value)
    if fields is not None:
        return _scrub_recursive(
            fields, key=None, extra_keys=extra_keys, query_re=query_re, depth=depth + 1
        )
    return _scrub_string(repr(value), query_re)  # what the renderer would write


def scrub_value(
    value: Any,
    *,
    key: str | None = None,
    extra_secret_keys: Collection[str] = (),
) -> Any:
    """Recursively redact sensitive keys, inline credentials, and secret wrappers."""
    extra_keys = _normalize_extra_keys(extra_secret_keys)
    query_re = _compile_query_secret_re(extra_keys) if extra_keys else _DEFAULT_QUERY_SECRET_RE
    return _scrub_recursive(value, key=key, extra_keys=extra_keys, query_re=query_re, depth=0)


def make_scrub_processor(
    extra_secret_keys: Collection[str] = (),
) -> Callable[[Any, str, MutableMapping[str, Any]], MutableMapping[str, Any]]:
    """Build a structlog processor scrubbing default and extra secret keys without global state."""
    extra_keys = _normalize_extra_keys(extra_secret_keys)
    query_re = _compile_query_secret_re(extra_keys) if extra_keys else _DEFAULT_QUERY_SECRET_RE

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


scrub_processor = make_scrub_processor()
"""Structlog processor redacting secret keys, inline credentials, and secret wrappers."""
