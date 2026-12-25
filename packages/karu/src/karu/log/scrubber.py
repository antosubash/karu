"""Secret scrubbing structlog processor for Karu loggers."""

from __future__ import annotations

import dataclasses
import inspect
import re
from collections import deque
from collections.abc import Callable, Collection, Mapping, MutableMapping, Set, ValuesView
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from functools import lru_cache
from pathlib import PurePath
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from karu._internal.json import is_secret_type
from karu._internal.password_fields import PASSWORD_FIELDS

REDACTED = "[REDACTED]"
_MAX_DEPTH = 16

SECRET_KEYS: frozenset[str] = PASSWORD_FIELDS | frozenset(
    {
        "access_key",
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
        "passphrase",
        "passwd",
        "private_key",
        "proxy_authorization",
        "redis_url",
        "remember_token",
        "secret",
        "secret_key",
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
_SECRET_KEY_SUFFIXES = tuple(f"_{name}" for name in SECRET_KEYS)

# Lengths are limited so that a long text without a match takes linear time.
_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]{0,31}://)([^/\s:@?#]*):([^/\s@?#]+)@")
# People paste database passwords unescaped, so this one runs up to the last "@"
# and only stops at a quote that ends the URL.
_DATABASE_USERINFO_RE = re.compile(
    r"((?:postgres(?:ql)?(?:\+\w{1,16})?|rediss?)://)([^/\s:]{0,128}):"
    r"((?:[^\s\"']|[\"'](?![\s,:;)\]}]|$)){1,256})@",
    re.IGNORECASE,
)
# For text that is only a URL, so the password can hold anything.
_WHOLE_URL_PASSWORD_RE = re.compile(r"(://[^:/]*):.*@", re.DOTALL)
# In names such as ``dbPassword`` and ``AWSSecretKey``.
_WORD_START_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_QUERY_NAME_RE = re.compile(r"[?&]([^?&=#\s'\"]{1,64})=")
_QUERY_VALUE_RE = re.compile(r"[^&#\s'\"]+")
# ``password='x'``, ``'password': 'x'`` and ``('password', 'x')``, as objects are shown.
_FIELD_NAME_RE = re.compile(
    r"""\b(\w{1,64})=|(['"])([\w-]{1,64})\2:\s?|\(b?(['"])([\w-]{1,64})\4,\s"""
)
# A quoted string (escaped when it is inside another one), a call or collection, or a bare word.
# A string that was cut off and a nested collection run to the end of the line, so that the rest
# of a traceback stays readable.
_FIELD_VALUE_RE = re.compile(
    r"""b?(?:'(?:[^'\\]|\\.)*+'|"(?:[^"\\]|\\.)*+"|\\++(['"]).*?(?<!\\)\\++\1|['"][^\n]*)"""
    r"""|b?\\++['"][^\n]*"""
    r"""|[\w.]*[(\[{](?:[^()\[\]{}]*[)\]}]|[^\n]*)"""
    r"""|[^\s,)\]}&'"]+""",
    re.DOTALL,
)
_INLINE_BEARER_RE = re.compile(r"\b(Bearer)\s+([A-Za-z0-9._~+/=-]+)", re.IGNORECASE)
_INLINE_BASIC_RE = re.compile(
    r"\b((?i:Basic))\s+"
    r"(?=[A-Za-z0-9+/=_-]*(?:[0-9+/=_-]|[a-z][A-Z]|[A-Z]{2,}[a-z]|[A-Z][a-z]+[A-Z]))"
    r"([A-Za-z0-9+/=_-]{4,})"
)

# One of these is in every text that a pattern above finds something in. Most values in a log line,
# such as a path or an id, have none, and don't need the slower search.
_MAY_HOLD_SECRET_RE = re.compile(r"""[\s=(]|://|['"]:""")
_MAX_CACHED_NAME = 64

__all__ = [
    "REDACTED",
    "SECRET_KEYS",
    "is_refused_secret",
    "is_secret_key",
    "make_scrub_processor",
    "scrub_processor",
    "scrub_url",
    "scrub_value",
]


def _normalize_key(key: str) -> str:
    return key.strip().lower().replace("-", "_")


def _key_text(key: Any) -> str:
    if isinstance(key, Enum):
        key = key.value
    return key.decode("latin-1") if isinstance(key, bytes) else str(key)


def _normalize_extra_keys(extra_secret_keys: Collection[str]) -> frozenset[str]:
    if not extra_secret_keys:
        return frozenset()
    return frozenset(_normalize_key(k) for k in extra_secret_keys if k and k.strip())


def _names_secret(key: str, extra_keys: frozenset[str]) -> bool:
    # A client can send long names, which must not fill the cache.
    check = _is_secret_name if len(key) <= _MAX_CACHED_NAME else _is_secret_name.__wrapped__
    return check(key, extra_keys)


@lru_cache(maxsize=1024)
def _is_secret_name(key: str, extra_keys: frozenset[str]) -> bool:
    return any(
        name in SECRET_KEYS or name in extra_keys or name.endswith(_SECRET_KEY_SUFFIXES)
        for name in (_normalize_key(key), _normalize_key(_WORD_START_RE.sub("_", key)))
    )


def is_secret_key(key: str, *, extra_secret_keys: Collection[str] = ()) -> bool:
    """Return True when key names a sensitive field (case-insensitive), as ``*_token`` does."""
    return _names_secret(key, _normalize_extra_keys(extra_secret_keys))


def is_refused_secret(value: Any) -> bool:
    """Return True for SecretStr, JsonSecretRefusal, or Hidden wrappers."""
    return is_secret_type(type(value))


_PLAIN_TYPES = (int, float, date, time, timedelta, Decimal, UUID, PurePath, Enum)
_LIST_TYPES = (list, tuple, Set, deque, ValuesView)
_LOG_KEY_TYPES = (str, int, float, type(None))  # the keys that json.dumps accepts


def _object_fields(value: Any) -> dict[str, Any] | None:
    """The fields that the generated ``repr`` of a dataclass, model or named tuple shows.

    ``None`` for any other object, and for a class with its own ``__repr__``, which may mask data.
    """
    own_repr = type(value).__repr__
    if isinstance(value, tuple):  # a named tuple
        if getattr(own_repr, "__module__", None) != "collections":
            return None
        return dict(zip(getattr(value, "_fields", ()), value, strict=False))
    if isinstance(value, BaseModel):
        if own_repr is not BaseModel.__repr__:
            return None
        return {name: item for name, item in value.__repr_args__() if name}
    if not dataclasses.is_dataclass(value) or isinstance(value, type):
        return None
    code = getattr(inspect.unwrap(own_repr), "__code__", None)
    if code is None or code.co_filename != "<string>":  # dataclasses compiles its own from text
        return None
    hidden = getattr(value, "_karu_hidden_fields", ())
    return {
        f.name: REDACTED if f.name in hidden else getattr(value, f.name, None)
        for f in dataclasses.fields(value)
        if f.repr
    }


class _Scrubber:
    """Redacts values with one set of secret key names."""

    __slots__ = ("_extra_keys",)

    def __init__(self, extra_secret_keys: Collection[str]) -> None:
        self._extra_keys = _normalize_extra_keys(extra_secret_keys)

    def scrub(self, value: Any, *, key: str | None = None, parents: tuple[int, ...] = ()) -> Any:
        """Return a redacted copy; ``parents`` are the ids of the objects ``value`` is inside."""
        if key is not None and _names_secret(key, self._extra_keys):
            return REDACTED
        if type(value) is not str and is_refused_secret(value):
            return REDACTED
        if type(value) is str and len(parents) < _MAX_DEPTH:
            return self._scrub_text(value)
        if value is None or isinstance(value, _PLAIN_TYPES):
            return value
        if len(parents) >= _MAX_DEPTH:
            return "[REDACTED:MAX_DEPTH]"
        if isinstance(value, str):
            return self._scrub_text(value)
        if id(value) in parents:
            return "..."
        inside = (*parents, id(value))
        if isinstance(value, _LIST_TYPES) and not hasattr(value, "_fields"):
            if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], (str, bytes)):
                name, item = value  # such as one of ``headers.items()``
                return self.scrub(name), self.scrub(item, key=_key_text(name), parents=inside)
            items = [self.scrub(item, parents=inside) for item in value]
            return tuple(items) if isinstance(value, tuple) else items
        if isinstance(value, Mapping):
            fields: Any = value
        else:
            own_form = getattr(type(value), "__structlog__", None)
            fields = own_form(value) if callable(own_form) else _object_fields(value)
        if fields is None:
            return self._scrub_text(repr(value))  # what the renderer would write
        if not isinstance(fields, Mapping):
            return self.scrub(fields, parents=inside)
        return {
            k if isinstance(k, _LOG_KEY_TYPES) else str(k): self.scrub(
                item, key=_key_text(k), parents=inside
            )
            for k, item in fields.items()
        }

    def _scrub_text(self, text: str) -> str:
        """Redact credentials in URLs, ``Authorization`` values, query strings and shown objects."""
        if type(text) is str and _MAY_HOLD_SECRET_RE.search(text) is None:
            return text
        cleaned = _DATABASE_USERINFO_RE.sub(rf"\1\2:{REDACTED}@", text)
        cleaned = _URL_USERINFO_RE.sub(rf"\1\2:{REDACTED}@", cleaned)
        cleaned = _INLINE_BEARER_RE.sub(rf"\1 {REDACTED}", cleaned)
        cleaned = _INLINE_BASIC_RE.sub(rf"\1 {REDACTED}", cleaned)
        cleaned = self._skip_secrets(cleaned, _QUERY_NAME_RE, _QUERY_VALUE_RE)
        return self._skip_secrets(cleaned, _FIELD_NAME_RE, _FIELD_VALUE_RE)

    def _skip_secrets(self, text: str, name_re: re.Pattern[str], value_re: re.Pattern[str]) -> str:
        """Redact the value after each secret name; other values can hold such names themselves."""
        parts: list[str] = []
        done = 0
        for field in name_re.finditer(text):
            name = field[field.lastindex or 0]
            if field.start() < done or not _names_secret(name, self._extra_keys):
                continue
            if value := value_re.match(text, field.end()):
                parts += text[done : field.end()], REDACTED
                done = value.end()
        return "".join((*parts, text[done:]))


def scrub_value(
    value: Any,
    *,
    key: str | None = None,
    extra_secret_keys: Collection[str] = (),
) -> Any:
    """Recursively redact sensitive keys, inline credentials, and secret wrappers."""
    return _Scrubber(extra_secret_keys).scrub(value, key=key)


def scrub_url(url: str) -> str:
    """Redact text that is one URL, even when its password has characters to escape."""
    return str(scrub_value(_WHOLE_URL_PASSWORD_RE.sub(rf"\1:{REDACTED}@", url)))


def make_scrub_processor(
    extra_secret_keys: Collection[str] = (),
) -> Callable[[Any, str, MutableMapping[str, Any]], MutableMapping[str, Any]]:
    """Build a structlog processor scrubbing default and extra secret keys without global state."""
    scrubber = _Scrubber(extra_secret_keys)

    def _processor(
        logger: Any,
        method_name: str,
        event_dict: MutableMapping[str, Any],
    ) -> MutableMapping[str, Any]:
        del logger, method_name
        for key in list(event_dict.keys()):
            event_dict[key] = scrubber.scrub(event_dict[key], key=str(key))
        return event_dict

    return _processor


scrub_processor = make_scrub_processor()
"""Structlog processor redacting secret keys, inline credentials, and secret wrappers."""
