"""Shared JSON encoder/decoder, SecretStr, and HTML-safe JSON."""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import math
from collections import deque
from collections.abc import Callable, Generator, Iterator
from contextvars import ContextVar
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from functools import partial
from typing import Any, ClassVar, NoReturn
from uuid import UUID

import pydantic
import pydantic_core
from pydantic import MISSING
from pydantic_core import core_schema


class SecretStr(pydantic.SecretStr):
    """Pydantic's ``SecretStr``, refused in JSON instead of written as asterisks."""

    __karu_refuse_json__: ClassVar[bool] = True

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: Any, handler: pydantic.GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        schema = super().__get_pydantic_core_schema__(source, handler)
        schema["serialization"] = core_schema.plain_serializer_function_ser_schema(
            _refuse_secret, return_schema=core_schema.str_schema(), when_used="json"
        )
        return schema


#: Types that JSON has as they are. Subclasses, such as an ``IntEnum``, are not among them.
_PLAIN_TYPES = frozenset({type(None), bool, int, float, str})


def _refuse_secret(value: object) -> NoReturn:
    raise TypeError(f"Refusing to serialize secret value of type {type(value).__name__} to JSON.")


def is_secret_type(tp: Any) -> bool:
    """Return True for a type that Karu never shows: it refuses JSON, or is left out of it."""
    return bool(getattr(tp, "__karu_refuse_json__", False) or getattr(tp, "__karu_hidden__", False))


def _is_secret_refusal(obj: Any) -> bool:
    return bool(getattr(type(obj), "__karu_refuse_json__", False))


def _format_decimal(obj: Decimal) -> str | float:
    if not obj.is_finite():
        return math.nan if obj.is_nan() else float(obj)
    return format(obj, "f")


def _json_key(key: Any) -> str:
    """The object key for ``key``, written as the same value is written elsewhere in the JSON."""
    if isinstance(key, Enum):
        key = key.value
    if key is None or isinstance(key, bool):
        return encode_json_str(key)
    if isinstance(key, (float, Decimal, date)):
        key = prepare_for_json(key)
    return str(key)


def visible_fields(obj: Any) -> dict[str, Any]:
    """Return a dataclass's fields without the hidden ones."""
    hidden: frozenset[str] = frozenset(getattr(obj, "_karu_hidden_fields", ()))
    names = (field.name for field in dataclasses.fields(obj))
    return {n: getattr(obj, n) for n in names if n not in hidden and not n.startswith("_karu_")}


#: The models whose hidden fields Pydantic left out, while a queue stores an event.
_dropped: ContextVar[list[type[Any]] | None] = ContextVar("karu_dropped_fields", default=None)


def drop_hidden(owner: type[Any], _value: object = None) -> bool:
    """Note that a dump leaves out a hidden field of ``owner``. Pydantic asks before each one."""
    if (dropped := _dropped.get()) is not None:
        dropped.append(owner)
    return True


@contextlib.contextmanager
def dropped_fields() -> Generator[list[type[Any]]]:
    """Collect the models that lose hidden fields in the dumps of this block."""
    dropped: list[type[Any]] = []
    token = _dropped.set(dropped)
    try:
        yield dropped
    finally:
        _dropped.reset(token)


def prepare_for_json(obj: Any, convert: Callable[[Any], Any] | None = None) -> Any:
    """Normalize Karu wrappers, hidden fields, and fail closed on secret types."""
    tp = type(obj)
    if obj is MISSING or (convert is None and tp in _PLAIN_TYPES):
        return obj
    if _is_secret_refusal(obj):
        _refuse_secret(obj)
    if bool(getattr(tp, "__karu_hidden__", False)):
        return MISSING
    prepare = prepare_for_json if convert is None else partial(prepare_for_json, convert=convert)
    if convert is not None:
        converted = convert(obj)
        if converted is not obj:
            return prepare(converted)
    if isinstance(obj, Decimal):
        return _format_decimal(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if convert is None and type(k) is str:
                vtp = type(v)
                if vtp in _PLAIN_TYPES:
                    out[k] = v  # most of what an API returns, so it skips the calls below
                    continue
                if vtp is datetime or vtp is date:
                    out[k] = v.isoformat()
                    continue
                if vtp is UUID:
                    out[k] = str(v)
                    continue
                prepared = prepare_for_json(v)
                if prepared is not MISSING:
                    out[k] = prepared
                continue
            if _is_secret_refusal(k):
                raise TypeError(
                    f"Refusing to serialize secret dict key of type {type(k).__name__} to JSON."
                )
            if bool(getattr(type(k), "__karu_hidden__", False)):
                raise TypeError(
                    f"Refusing to serialize hidden dict key of type {type(k).__name__} to JSON."
                )
            prepared = prepare(v)
            if prepared is not MISSING:
                out[_json_key(k)] = prepared
        return out
    if isinstance(obj, (list, tuple, set, frozenset)):
        if convert is None:
            res: list[Any] = []
            for v in obj:
                vtp = type(v)
                if vtp in _PLAIN_TYPES:
                    res.append(v)
                elif vtp is datetime or vtp is date:
                    res.append(v.isoformat())
                elif vtp is UUID:
                    res.append(str(v))
                elif (item := prepare_for_json(v)) is not MISSING:
                    res.append(item)
            return res
        return [item for item in (prepare(v) for v in obj) if item is not MISSING]
    to_json = getattr(tp, "__karu_json__", None)
    if callable(to_json):  # explicit JSON shape (e.g. paginators' to_dict())
        return prepare(to_json(obj))
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        prepared_fields = {name: prepare(value) for name, value in visible_fields(obj).items()}
        return {name: val for name, val in prepared_fields.items() if val is not MISSING}
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return prepare(obj.model_dump(mode="python"))
    if isinstance(obj, Enum):
        return prepare(obj.value)
    if isinstance(obj, (deque, Iterator)):
        # The encoder accepts these too, and would write the hidden fields of models in them.
        return prepare(list(obj))
    return obj


def _json_fallback(obj: Any) -> NoReturn:
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def encode_json(obj: Any, *, convert: Callable[[Any], Any] | None = None) -> bytes:
    """Encode obj to UTF-8 JSON bytes using pydantic_core with secret protection.

    ``convert`` may replace any value, at every depth, before its default encoding applies. It
    never gets secret or hidden values, and must return a value it already converted unchanged.
    """
    prepared = prepare_for_json(obj, convert)
    if prepared is MISSING:
        return b"null"
    return pydantic_core.to_json(prepared, fallback=_json_fallback)


def encode_json_str(obj: Any) -> str:
    """Encode obj to a JSON string using pydantic_core with secret protection."""
    return encode_json(obj).decode("utf-8")


def encode_client_json(obj: Any) -> bytes:
    """Encode ``obj`` for browsers and other programs: ``NaN`` and infinity become ``null``.

    JSON has no such numbers, and ``JSON.stringify`` does the same. ``encode_json`` keeps them, for
    values that Karu itself reads back.
    """
    prepared = prepare_for_json(obj)
    if prepared is MISSING:
        return b"null"
    return pydantic_core.to_json(prepared, inf_nan_mode="null", fallback=_json_fallback)


def decode_json(data: bytes | str) -> Any:
    """Decode UTF-8 JSON bytes or string using pydantic_core."""
    return pydantic_core.from_json(data)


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
    raw = encode_client_json(obj).decode()
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
