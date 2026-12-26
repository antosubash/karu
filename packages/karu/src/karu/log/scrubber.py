"""Secret scrubbing structlog processor for Karu loggers."""

from __future__ import annotations

import dataclasses
import inspect
import re
from collections import Counter, deque
from collections.abc import Callable, Collection, Iterable, Mapping, MutableMapping, Set, ValuesView
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import PurePath
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from karu._internal.json import is_secret_type
from karu.log._secret_text import (
    OPTION_RE,
    REDACTED,
    SECRET_KEYS,
    names_secret,
    normalize_extra_keys,
    normalize_key,
    redact_text,
)

_MAX_DEPTH = 16
# What Pydantic's ``errors()`` has for each error, next to the ``input`` that was wrong.
_ERROR_DETAILS = frozenset({"type", "loc", "msg"})
# For text that is only a URL, so the password can hold anything.
_WHOLE_URL_PASSWORD_RE = re.compile(r"(://[^:/]*):.*@", re.DOTALL)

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


def _key_text(key: Any) -> str:
    if isinstance(key, Enum):
        key = key.value
    return key.decode("latin-1") if isinstance(key, bytes) else str(key)


def is_secret_key(key: str, *, extra_secret_keys: Collection[str] = ()) -> bool:
    """Return True when key names a sensitive field (case-insensitive), as ``*_token`` does."""
    return names_secret(key, normalize_extra_keys(extra_secret_keys))


def is_refused_secret(value: Any) -> bool:
    """Return True for SecretStr, JsonSecretRefusal, or Hidden wrappers."""
    return is_secret_type(type(value))


_PLAIN_TYPES = (int, float, date, time, timedelta, Decimal, UUID)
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


def _is_pair(value: Any) -> bool:
    """Whether ``value`` is a name and its value. A list is one only with a header's bytes."""
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        return False
    return isinstance(value[0], (str, bytes) if isinstance(value, tuple) else bytes)


def _next_free_key(key: str, taken: Mapping[Any, Any], repeats: Counter[str]) -> str:
    """``key`` with a number, for keys that differ only in the secret that was redacted."""
    while True:
        repeats[key] += 1
        name = f"{key} ({repeats[key] + 1})"
        if name not in taken:
            return name


def _hide_rejected_input(error: dict[Any, Any]) -> None:
    """Redact what one of Pydantic's ``errors()`` repeats of the input."""
    if "input" in error:
        error["input"] = REDACTED
    context = error.get("ctx")
    if isinstance(context, dict) and "tag" in context:
        context["tag"] = REDACTED


_EXACT_PLAIN = frozenset({type(None), bool, int, float})


class _Scrubber:
    """Redacts values with one set of secret key names."""

    __slots__ = ("_extra_keys",)

    def __init__(self, extra_secret_keys: Collection[str]) -> None:
        self._extra_keys = normalize_extra_keys(extra_secret_keys)

    def scrub(self, value: Any, *, key: str | None = None, parents: tuple[int, ...] = ()) -> Any:
        """Return a redacted copy; ``parents`` are the ids of the objects ``value`` is inside."""
        if key is not None and self._names_secret(key):
            return REDACTED
        vtp = type(value)
        if vtp is str and len(parents) < _MAX_DEPTH:  # most values
            return redact_text(value, self._extra_keys)
        if vtp in _EXACT_PLAIN:
            return value
        if is_refused_secret(value):
            return REDACTED
        if isinstance(value, Enum):
            return self._scrub_member(value, parents)
        if isinstance(value, _PLAIN_TYPES):
            return value
        if isinstance(value, PurePath):
            shown = self._scrub_text(str(value))
            return value if shown == str(value) else shown
        if len(parents) >= _MAX_DEPTH:
            return "[REDACTED:MAX_DEPTH]"
        if isinstance(value, str):
            return self._scrub_text(value)
        if id(value) in parents:
            return "..."
        inside = (*parents, id(value))
        if isinstance(value, _LIST_TYPES) and not hasattr(value, "_fields"):
            if _is_pair(value):
                name, item = value  # such as one of ``headers.items()``
                pair = self.scrub(name), self.scrub(item, key=_key_text(name), parents=inside)
                return pair if isinstance(value, tuple) else list(pair)
            items = self._scrub_items(value, inside)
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
        shown: dict[Any, Any] = {}
        repeats: Counter[str] = Counter()
        for k, item in fields.items():
            name = self.scrub_key(k)
            if isinstance(name, str) and name in shown:
                name = _next_free_key(name, shown, repeats)
            shown[name] = self.scrub(item, key=_key_text(k), parents=inside)
        if shown.keys() >= _ERROR_DETAILS:
            _hide_rejected_input(shown)
        return shown

    def scrub_key(self, key: Any) -> Any:
        """Return ``key`` as a key that a log line can have, without secrets."""
        if type(key) is str and key.isidentifier():  # most keys
            return key
        if isinstance(key, _LOG_KEY_TYPES) and not isinstance(key, str):
            return key
        return self._scrub_text(key if isinstance(key, str) else str(key))

    def _scrub_items(self, items: Iterable[Any], parents: tuple[int, ...]) -> list[Any]:
        scrubbed: list[Any] = []
        option: str | None = None  # ``--password``, whose value is the next item of a command
        for item in items:
            is_option = isinstance(item, str) and OPTION_RE.match(item) is not None
            scrubbed.append(self.scrub(item, key=None if is_option else option, parents=parents))
            option = item if is_option and item.startswith("--") else None
        return scrubbed

    def _scrub_member(self, member: Enum, parents: tuple[int, ...]) -> Any:
        """Return ``member`` itself, unless its value holds a secret or its name says so."""
        value = member.value
        # An empty flag has no name, and a number is more often an error code than a secret.
        is_secret = bool(member._name_) and self._names_secret(member._name_)
        if (
            is_secret
            and not isinstance(value, int)
            and not self._is_field_name(value, member._name_)
        ):
            return REDACTED
        if isinstance(value, _PLAIN_TYPES):
            return member
        before = value if isinstance(value, str) else repr(value)
        cleaned = self.scrub(value, parents=parents)
        shown = cleaned if isinstance(cleaned, str) else repr(cleaned)
        return member if shown == before else cleaned

    def _is_field_name(self, value: Any, member_name: str) -> bool:
        """Whether ``value`` is the name of a field, as in ``RESET = "password_reset_token"``."""
        if not isinstance(value, str) or not self._names_secret(value):
            return False
        name, field = normalize_key(member_name), normalize_key(value)
        if field in SECRET_KEYS or field in self._extra_keys:
            return True
        return field.endswith(name) and not any(letter.isdigit() for letter in field)

    def _names_secret(self, key: str) -> bool:
        return names_secret(key, self._extra_keys)

    def _scrub_text(self, text: str) -> str:
        return redact_text(text, self._extra_keys)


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
    extra = scrubber._extra_keys
    scrub = scrubber.scrub
    scrub_key = scrubber.scrub_key

    def _processor(
        logger: Any,
        method_name: str,
        event_dict: MutableMapping[str, Any],
    ) -> MutableMapping[str, Any]:
        del logger, method_name
        renames: list[tuple[Any, Any, Any]] | None = None
        for key, raw_value in event_dict.items():
            if type(key) is str:
                key_str = key
                shown: Any = key if key.isidentifier() else scrub_key(key)
            else:
                key_str = str(key)
                shown = scrub_key(key)
            if names_secret(key_str, extra):
                value: Any = REDACTED
            else:
                vtp = type(raw_value)
                if vtp is str:
                    value = redact_text(raw_value, extra)
                elif vtp in _EXACT_PLAIN:
                    value = raw_value
                else:
                    value = scrub(raw_value)
            if shown != key:
                if renames is None:
                    renames = [(key, shown, value)]
                else:
                    renames.append((key, shown, value))
            elif value is not raw_value:
                event_dict[key] = value
        if renames is not None:
            repeats: Counter[str] = Counter()
            for key, shown, value in renames:
                del event_dict[key]
                if shown in event_dict:
                    shown = _next_free_key(shown, event_dict, repeats)
                event_dict[shown] = value
        return event_dict

    return _processor


scrub_processor = make_scrub_processor()
"""Structlog processor redacting secret keys, inline credentials, and secret wrappers."""
