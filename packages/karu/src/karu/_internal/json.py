"""Shared JSON encoder/decoder, SecretStr, and HTML-safe JSON."""

from __future__ import annotations

import dataclasses
from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar
from uuid import UUID

import pydantic
import pydantic_core
from pydantic import MISSING


class SecretStr(pydantic.SecretStr):
    """Pydantic's ``SecretStr``, which Karu's JSON encoder refuses instead of writing asterisks."""

    __karu_refuse_json__: ClassVar[bool] = True

    def __bool__(self) -> bool:
        return bool(self._secret_value)


def _is_secret_refusal(obj: Any) -> bool:
    if isinstance(obj, SecretStr):
        return True
    return bool(getattr(type(obj), "__karu_refuse_json__", False))


def _format_decimal(obj: Decimal) -> str:
    if not obj.is_finite():
        raise ValueError(f"Cannot serialize non-finite Decimal {obj!r} to JSON.")
    return format(obj, "f")


def _prepare_for_json(obj: Any) -> Any:
    """Normalize Karu wrappers, hidden fields, and fail closed on secret types."""
    if obj is None or obj is MISSING or type(obj) in (bool, int, float, str):
        return obj
    if _is_secret_refusal(obj):
        raise TypeError(f"Refusing to serialize secret value of type {type(obj).__name__} to JSON.")
    if bool(getattr(type(obj), "__karu_hidden__", False)):
        return MISSING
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
            prepared = _prepare_for_json(v)
            if prepared is not MISSING:
                out[str(k)] = prepared
        return out
    if isinstance(obj, (list, tuple)):
        return [item for item in (_prepare_for_json(v) for v in obj) if item is not MISSING]
    to_json = getattr(type(obj), "__karu_json__", None)
    if callable(to_json):  # explicit JSON shape (e.g. paginators' to_dict())
        return _prepare_for_json(to_json(obj))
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
            prepared = _prepare_for_json(val)
            if prepared is not MISSING:
                out[field.name] = prepared
        return out
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return _prepare_for_json(obj.model_dump(mode="python"))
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


def encode_json(obj: Any) -> bytes:
    """Encode obj to UTF-8 JSON bytes using pydantic_core with secret protection."""
    prepared = _prepare_for_json(obj)
    if prepared is MISSING:
        return b"null"
    return pydantic_core.to_json(prepared, fallback=_json_fallback)


def encode_json_str(obj: Any) -> str:
    """Encode obj to a JSON string using pydantic_core with secret protection."""
    return encode_json(obj).decode("utf-8")


def decode_json(data: bytes | str) -> Any:
    """Decode UTF-8 JSON bytes or string using pydantic_core."""
    return pydantic_core.from_json(data)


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
