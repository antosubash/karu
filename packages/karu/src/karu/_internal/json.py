"""Shared JSON encoder/decoder, Sometimes[T], SecretStr, and HTML-safe JSON."""

from __future__ import annotations

import copy
import dataclasses
import math
import sys
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from functools import partial
from typing import Any, ClassVar, Final
from uuid import UUID

import pydantic_core
from pydantic_core import core_schema


class _UnsetType:
    """Singleton sentinel distinguishing omitted keys from explicit None."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False

    def __copy__(self) -> _UnsetType:
        return UNSET

    def __deepcopy__(self, memo: Any) -> _UnsetType:
        return UNSET


UNSET: Final[_UnsetType] = _UnsetType()


class SecretStr:
    """Secret string wrapper that redacts repr/str and refuses plain JSON encoding."""

    __slots__ = ("_value",)
    __karu_refuse_json__: ClassVar[bool] = True

    def __init__(self, value: str) -> None:
        self._value = value

    def get_secret_value(self) -> str:
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, SecretStr):
            return self._value == other._value
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._value)

    def __repr__(self) -> str:
        return "SecretStr('**********')"

    def __str__(self) -> str:
        return "**********"

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: Any,
        handler: Any,
    ) -> core_schema.CoreSchema:
        def validate(value: Any) -> SecretStr:
            if isinstance(value, SecretStr):
                return value
            if isinstance(value, str):
                return cls(value)
            raise TypeError("Expected a string for SecretStr")

        return core_schema.no_info_plain_validator_function(validate)


class Sometimes[T]:
    """Generic wrapper distinguishing omitted fields (UNSET) from explicit values."""

    __slots__ = ("_value",)

    def __init__(self, value: T | _UnsetType = UNSET) -> None:
        self._value = value

    @property
    def is_set(self) -> bool:
        return not isinstance(self._value, _UnsetType)

    @property
    def value(self) -> T:
        if isinstance(self._value, _UnsetType):
            raise ValueError("Sometimes value is UNSET; check .is_set first.")
        return self._value

    def value_or[D](self, default: D) -> T | D:
        if isinstance(self._value, _UnsetType):
            return default
        return self._value

    def __bool__(self) -> bool:
        return self.is_set

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Sometimes):
            return self._value == other._value
        return NotImplemented

    def __repr__(self) -> str:
        if isinstance(self._value, _UnsetType):
            return "Sometimes(UNSET)"
        return f"Sometimes({self._value!r})"

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: Any,
        handler: Any,
    ) -> core_schema.CoreSchema:
        args = getattr(source_type, "__args__", ())
        inner_schema = handler(args[0]) if args else core_schema.any_schema()
        wrapped = core_schema.no_info_after_validator_function(cls, inner_schema)
        return core_schema.with_default_schema(
            core_schema.union_schema(
                [
                    core_schema.is_instance_schema(cls),
                    wrapped,
                ]
            ),
            default=cls(UNSET),
        )


def _is_secret_refusal(obj: Any) -> bool:
    if isinstance(obj, SecretStr):
        return True
    return bool(getattr(type(obj), "__karu_refuse_json__", False))


def _format_decimal(obj: Decimal) -> str:
    if not obj.is_finite():
        raise ValueError(f"Cannot serialize non-finite Decimal {obj!r} to JSON.")
    return format(obj, "f")


def _json_key(key: Any) -> str:
    """The object key for ``key``, written as the same value is written elsewhere in the JSON."""
    if isinstance(key, Enum):
        key = key.value
    if key is None or isinstance(key, bool):
        return encode_json_str(key)
    if isinstance(key, (float, Decimal, date)):
        key = _prepare_for_json(key)
    return str(key)


def _prepare_for_json(obj: Any, convert: Callable[[Any], Any] | None = None) -> Any:
    """Normalize Karu wrappers, hidden fields, and fail closed on secret types."""
    if convert is None and (obj is None or type(obj) in (bool, int, str)):
        return obj
    prepare = partial(_prepare_for_json, convert=convert)
    if _is_secret_refusal(obj):
        raise TypeError(f"Refusing to serialize secret value of type {type(obj).__name__} to JSON.")
    if bool(getattr(type(obj), "__karu_hidden__", False)):
        return UNSET
    if convert is not None:
        converted = convert(obj)
        if converted is not obj:
            return prepare(converted)
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError(f"Cannot serialize non-finite float {obj!r} to JSON.")
        return obj
    if isinstance(obj, Sometimes):
        if not obj.is_set:
            return UNSET
        return prepare(obj.value)
    if isinstance(obj, Decimal):
        return _format_decimal(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if _is_secret_refusal(k):
                raise TypeError(
                    f"Refusing to serialize secret dict key of type {type(k).__name__} to JSON."
                )
            if bool(getattr(type(k), "__karu_hidden__", False)):
                raise TypeError(
                    f"Refusing to serialize hidden dict key of type {type(k).__name__} to JSON."
                )
            prepared = prepare(v)
            if prepared is not UNSET:
                out[_json_key(k)] = prepared
        return out
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [item for item in (prepare(v) for v in obj) if item is not UNSET]
    to_json = getattr(type(obj), "__karu_json__", None)
    if callable(to_json):  # explicit JSON shape (e.g. paginators' to_dict())
        return prepare(to_json(obj))
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        hidden: frozenset[str] = frozenset(getattr(obj, "_karu_hidden_fields", ()))
        loaded: frozenset[str] | None = getattr(obj, "_karu_loaded_relations", None)
        relations: frozenset[str] = frozenset(getattr(obj, "_karu_relation_fields", ()))
        out = {}
        for field in dataclasses.fields(obj):
            if field.name.startswith("_karu_") or field.name in hidden:
                continue
            if loaded is not None and field.name in relations and field.name not in loaded:
                continue
            val = getattr(obj, field.name)
            prepared = prepare(val)
            if prepared is not UNSET:
                out[field.name] = prepared
        return out
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return prepare(obj.model_dump(mode="python"))
    return obj


def _json_fallback(obj: Any) -> Any:
    if _is_secret_refusal(obj):
        raise TypeError(f"Refusing to serialize secret value of type {type(obj).__name__} to JSON.")
    if isinstance(obj, Decimal):
        return _format_decimal(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def encode_json(obj: Any, *, convert: Callable[[Any], Any] | None = None) -> bytes:
    """Encode obj to UTF-8 JSON bytes using pydantic_core with secret protection.

    ``convert`` may replace any value, at every depth, before its default encoding applies. It
    never gets secret or hidden values, and must return a value it already converted unchanged.
    """
    prepared = _prepare_for_json(obj, convert)
    if prepared is UNSET:
        return b"null"
    return pydantic_core.to_json(prepared, fallback=_json_fallback)


def encode_json_str(obj: Any) -> str:
    """Encode obj to a JSON string using pydantic_core with secret protection."""
    return encode_json(obj).decode("utf-8")


def decode_json(data: bytes | str) -> Any:
    """Decode UTF-8 JSON bytes or string using pydantic_core."""
    return pydantic_core.from_json(data)


def _is_finite_json(value: Any) -> bool:
    if isinstance(value, (int, float)):  # a longer whole number is infinity in a float field
        return abs(value) <= sys.float_info.max
    if isinstance(value, dict):
        return all(map(_is_finite_json, value.values()))
    return not isinstance(value, list) or all(map(_is_finite_json, value))


def decode_client_json(data: bytes | str) -> Any:
    """Decode JSON from a request; ``ValueError`` also for numbers that JSON can't hold.

    ``NaN``, ``Infinity`` and ``1e999`` would otherwise fail later, in ``encode_json``.
    """
    value = decode_json(data)
    if not _is_finite_json(value):
        raise ValueError("JSON numbers must be finite.")
    return value


def json_value(obj: Any) -> Any:
    """Return ``obj`` as it will look once it has been stored as JSON and read back."""
    if obj is None or type(obj) in (bool, int, str):
        return obj
    return decode_json(encode_json(obj))


def copy_value(val: Any) -> Any:
    """Deep-copy ``val`` so a caller can change it, skipping immutable scalars."""
    if val is None or type(val) in (bool, int, float, str):
        return val
    return copy.deepcopy(val)


def html_safe_json_dumps(obj: Any) -> str:
    """Serialize JSON safely for embedding inside HTML <script> tags.

    Escapes '<', '>', '&', U+2028, and U+2029 so untrusted data cannot break out
    of a <script> block or trigger JS parser issues.
    """
    raw = encode_json_str(obj)
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
