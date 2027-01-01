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
from functools import lru_cache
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


#: Exact types that ``pydantic_core.to_json`` serializes identically to ``prepare_for_json``
#: and that can never be secret or hidden subclasses (exact ``type()`` match only).
_DIRECT_TYPES = frozenset({type(None), bool, int, float, str, date, UUID})


def _refuse_secret(value: object) -> NoReturn:
    raise TypeError(f"Refusing to serialize secret value of type {type(value).__name__} to JSON.")


def is_secret_type(tp: Any) -> bool:
    """Return True for a type that Karu never shows: it refuses JSON, or is left out of it."""
    return bool(getattr(tp, "__karu_refuse_json__", False) or getattr(tp, "__karu_hidden__", False))


def _is_secret_refusal(obj: Any) -> bool:
    return bool(
        getattr(type(obj), "__karu_refuse_json__", False) or isinstance(obj, pydantic.SecretStr)
    )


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


_NESTED_MODEL_SCHEMA_TYPES = frozenset(
    {"model", "definition-ref", "any", "dataclass", "typed-dict"}
)


def _schema_disallows_fast_dump(schema: Any, *, in_field: bool = False) -> bool:
    """Return True if a pydantic_core schema cannot be dumped by reading ``obj.__dict__``."""
    if isinstance(schema, dict):
        if "serialization" in schema or schema.get("serialization_exclude"):
            return True
        if schema.get("serialization_exclude_if") is not None:
            return True
        schema_type = schema.get("type")
        if in_field and schema_type in _NESTED_MODEL_SCHEMA_TYPES:
            return True
        next_in_field = in_field or schema_type == "model-field"
        return any(_schema_disallows_fast_dump(v, in_field=next_in_field) for v in schema.values())
    if isinstance(schema, (list, tuple)):
        return any(_schema_disallows_fast_dump(v, in_field=in_field) for v in schema)
    return False


@lru_cache(maxsize=256)
def _is_fast_model_class_cached(cls: type[Any]) -> bool:
    """Cached check for complete BaseModel classes whose ``model_dump(mode='python')`` is plain."""
    if not issubclass(cls, pydantic.BaseModel) or issubclass(cls, pydantic.RootModel):
        return False
    if cls.model_dump is not pydantic.BaseModel.model_dump:
        return False
    if bool(cls.model_config.get("serialize_by_alias")):
        return False
    if getattr(cls, "__karu_json__", None) is not None:
        return False
    decorators = getattr(cls, "__pydantic_decorators__", None)
    if decorators is not None and (
        decorators.field_serializers or decorators.model_serializers or decorators.computed_fields
    ):
        return False
    schema = getattr(cls, "__pydantic_core_schema__", None)
    if not isinstance(schema, dict):
        return False
    return not _schema_disallows_fast_dump(schema)


def _is_fast_model_class(cls: type[Any]) -> bool:
    """Return True if ``cls.model_dump(mode='python')`` equals a plain copy of ``obj.__dict__``."""
    if not getattr(cls, "__pydantic_complete__", False):
        return False
    return _is_fast_model_class_cached(cls)


def _prepare_dict_items(items: Any) -> dict[str, Any]:
    """Fast-path dict/model field preparation when ``convert is None`` and keys are strings."""
    out: dict[str, Any] = {}
    for k, v in items:
        vtp = type(v)
        if vtp in _PLAIN_TYPES:
            out[k] = v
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
    return out


def _check_non_str_key(key: Any) -> str:
    if _is_secret_refusal(key):
        raise TypeError(
            f"Refusing to serialize secret dict key of type {type(key).__name__} to JSON."
        )
    if bool(getattr(type(key), "__karu_hidden__", False)):
        raise TypeError(
            f"Refusing to serialize hidden dict key of type {type(key).__name__} to JSON."
        )
    return _json_key(key)


def _prepare_dict_cow(obj: dict[Any, Any]) -> dict[str, Any]:
    """Copy-on-write preparation for an exact ``dict`` headed to ``pydantic_core.to_json``."""
    it = iter(obj.items())
    for k, v in it:
        if type(k) is not str:
            rebuilt: dict[str, Any] = {}
            for pk, pv in obj.items():
                if pk is k:
                    break
                rebuilt[pk] = pv
            key_str = _check_non_str_key(k)
            nv = _prepare(v, None, True)
            if nv is not MISSING:
                rebuilt[key_str] = nv
            for rk, rv in it:
                rkey = rk if type(rk) is str else _check_non_str_key(rk)
                nv = _prepare(rv, None, True)
                if nv is not MISSING:
                    rebuilt[rkey] = nv
            return rebuilt
        vtp = type(v)
        if vtp in _DIRECT_TYPES:
            continue
        if v is MISSING:
            nv = MISSING
        elif vtp is dict:
            nv = _prepare_dict_cow(v)
            if nv is v:
                continue
        elif vtp is list:
            nv = _prepare_list_cow(v)
            if nv is v:
                continue
        elif vtp is datetime:
            nv = v.isoformat()
        elif vtp is Decimal:
            nv = _format_decimal(v)
        else:
            nv = _prepare(v, None, True)
            if nv is v and nv is not MISSING:
                continue
        out = obj.copy()
        if nv is MISSING:
            del out[k]
        else:
            out[k] = nv
        for rk, rv in it:
            if type(rk) is not str:
                # Preserve exact insertion order AND reuse already-prepared values in ``out``.
                rebuilt = {}
                for pk in obj:
                    if pk is rk:
                        break
                    if pk in out:
                        rebuilt[pk] = out[pk]
                key_str = _check_non_str_key(rk)
                nv = _prepare(rv, None, True)
                if nv is not MISSING:
                    rebuilt[key_str] = nv
                for tk, tv in it:
                    tkey = tk if type(tk) is str else _check_non_str_key(tk)
                    nv = _prepare(tv, None, True)
                    if nv is not MISSING:
                        rebuilt[tkey] = nv
                return rebuilt
            rvtp = type(rv)
            if rvtp in _DIRECT_TYPES:
                continue
            if rv is MISSING:
                del out[rk]
            elif rvtp is dict:
                nv = _prepare_dict_cow(rv)
                if nv is not rv:
                    out[rk] = nv
            elif rvtp is list:
                nv = _prepare_list_cow(rv)
                if nv is not rv:
                    out[rk] = nv
            elif rvtp is datetime:
                out[rk] = rv.isoformat()
            elif rvtp is Decimal:
                out[rk] = _format_decimal(rv)
            else:
                nv = _prepare(rv, None, True)
                if nv is MISSING:
                    del out[rk]
                elif nv is not rv:
                    out[rk] = nv
        return out
    return obj


def _prepare_list_cow(obj: list[Any]) -> list[Any]:
    """Copy-on-write preparation for an exact ``list`` headed to ``pydantic_core.to_json``."""
    for i, v in enumerate(obj):
        vtp = type(v)
        if vtp in _DIRECT_TYPES:
            continue
        if v is MISSING:
            nv: Any = MISSING
        elif vtp is dict:
            nv = _prepare_dict_cow(v)
            if nv is v:
                continue
        elif vtp is list:
            nv = _prepare_list_cow(v)
            if nv is v:
                continue
        elif vtp is datetime:
            nv = v.isoformat()
        elif vtp is Decimal:
            nv = _format_decimal(v)
        else:
            nv = _prepare(v, None, True)
            if nv is v and nv is not MISSING:
                continue
        out = obj[:i]
        if nv is not MISSING:
            out.append(nv)
        for rv in obj[i + 1 :]:
            rvtp = type(rv)
            if rvtp in _DIRECT_TYPES:
                out.append(rv)
            elif rv is MISSING:
                continue
            elif rvtp is dict:
                out.append(_prepare_dict_cow(rv))
            elif rvtp is list:
                out.append(_prepare_list_cow(rv))
            elif rvtp is datetime:
                out.append(rv.isoformat())
            elif rvtp is Decimal:
                out.append(_format_decimal(rv))
            elif (item := _prepare(rv, None, True)) is not MISSING:
                out.append(item)
        return out
    return obj


def _prepare(obj: Any, convert: Callable[[Any], Any] | None, direct: bool) -> Any:
    """Normalize Karu wrappers, hidden fields, and fail closed on secret types.

    When ``direct`` is True (``convert`` is None), exact ``dict``/``list`` containers are prepared
    copy-on-write and exact ``date``/``UUID`` values are passed straight to ``pydantic_core``.
    """
    tp = type(obj)
    if direct:
        if tp in _DIRECT_TYPES or obj is MISSING:
            return obj
        if tp is dict:
            return _prepare_dict_cow(obj)
        if tp is list:
            return _prepare_list_cow(obj)
    elif obj is MISSING or (convert is None and tp in _PLAIN_TYPES):
        return obj
    if _is_secret_refusal(obj):
        _refuse_secret(obj)
    if bool(getattr(tp, "__karu_hidden__", False)):
        return MISSING
    if convert is not None:
        converted = convert(obj)
        if converted is not obj:
            return _prepare(converted, convert, False)
    if isinstance(obj, Decimal):
        return _format_decimal(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if type(k) is str:
                if convert is None:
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
                prepared = _prepare(v, convert, direct)
                if prepared is not MISSING:
                    out[k] = prepared
                continue
            key_str = _check_non_str_key(k)
            prepared = _prepare(v, convert, direct)
            if prepared is not MISSING:
                out[key_str] = prepared
        return out
    if isinstance(obj, (list, tuple, set, frozenset)):
        if convert is None and not direct:
            res: list[Any] = []
            for v in obj:
                vtp = type(v)
                if vtp in _PLAIN_TYPES:
                    res.append(v)
                elif vtp is datetime or vtp is date:
                    res.append(v.isoformat())
                elif vtp is UUID:
                    res.append(str(v))
                elif (item := _prepare(v, None, False)) is not MISSING:
                    res.append(item)
            return res
        return [item for item in (_prepare(v, convert, direct) for v in obj) if item is not MISSING]
    to_json = getattr(tp, "__karu_json__", None)
    if callable(to_json):  # explicit JSON shape (e.g. paginators' to_dict())
        return _prepare(to_json(obj), convert, direct)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        prepared_fields = {
            name: _prepare(value, convert, direct) for name, value in visible_fields(obj).items()
        }
        return {name: val for name, val in prepared_fields.items() if val is not MISSING}
    if (
        convert is None
        and _is_fast_model_class(tp)
        and not obj.model_extra
        and _dropped.get() is None
    ):
        return (
            _prepare_dict_cow(obj.__dict__) if direct else _prepare_dict_items(obj.__dict__.items())
        )
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return _prepare(obj.model_dump(mode="python"), convert, direct)
    if isinstance(obj, Enum):
        return _prepare(obj.value, convert, direct)
    if isinstance(obj, (deque, Iterator)):
        # The encoder accepts these too, and would write the hidden fields of models in them.
        return _prepare(list(obj), convert, direct)
    return obj


def prepare_for_json(obj: Any, convert: Callable[[Any], Any] | None = None) -> Any:
    """Normalize Karu wrappers, hidden fields, and fail closed on secret types."""
    return _prepare(obj, convert, False)


def _json_fallback(obj: Any) -> NoReturn:
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def encode_json(obj: Any, *, convert: Callable[[Any], Any] | None = None) -> bytes:
    """Encode obj to UTF-8 JSON bytes using pydantic_core with secret protection.

    ``convert`` may replace any value, at every depth, before its default encoding applies. It
    never gets secret or hidden values, and must return a value it already converted unchanged.
    """
    prepared = _prepare(obj, convert, convert is None)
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
    prepared = _prepare(obj, None, True)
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
