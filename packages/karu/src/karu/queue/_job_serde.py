"""JSON payload serialization, coercion, and dataclass reconstruction for jobs."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from typing import Any, get_type_hints
from uuid import UUID

from karu._internal.json import decode_json, encode_json

__all__ = [
    "coerce_value",
    "construct_job",
    "extract_payload",
    "json_roundtrip_dict",
]


def json_roundtrip_dict(raw: Mapping[str, Any]) -> dict[str, Any]:
    encoded = encode_json(dict(raw))
    decoded = decode_json(encoded)
    if not isinstance(decoded, dict):
        raise ValueError("Serialized job payload must be a JSON object.")
    return decoded


def coerce_value(value: Any, hint: Any) -> Any:
    if value is None or hint is None or hint is Any:
        return value
    if hint is datetime and isinstance(value, str):
        return datetime.fromisoformat(value)
    if hint is date and isinstance(value, str):
        return date.fromisoformat(value)
    if hint is UUID and isinstance(value, str):
        return UUID(value)
    if hint is Decimal and isinstance(value, (str, int, float)):
        return Decimal(str(value))
    origin = getattr(hint, "__origin__", None)
    if origin is tuple and isinstance(value, list):
        return tuple(value)
    return value


def extract_payload(job_obj: Any) -> dict[str, Any]:
    if hasattr(job_obj, "to_payload") and callable(job_obj.to_payload):
        return json_roundtrip_dict(job_obj.to_payload())
    if dataclasses.is_dataclass(job_obj) and not isinstance(job_obj, type):
        raw = {f.name: getattr(job_obj, f.name) for f in dataclasses.fields(job_obj)}
        return json_roundtrip_dict(raw)
    if hasattr(job_obj, "__dict__"):
        raw = {k: v for k, v in vars(job_obj).items() if not k.startswith("_") and not callable(v)}
        return json_roundtrip_dict(raw)
    return {}


def construct_job(cls: Any, payload: Mapping[str, Any]) -> Any:
    if hasattr(cls, "from_payload") and callable(cls.from_payload):
        return cls.from_payload(dict(payload))
    if dataclasses.is_dataclass(cls):
        try:
            hints = get_type_hints(cls)
        except Exception:
            hints = {}
        kwargs: dict[str, Any] = {}
        for field in dataclasses.fields(cls):
            if field.name in payload:
                kwargs[field.name] = coerce_value(payload[field.name], hints.get(field.name))
        return cls(**kwargs)
    return cls(**dict(payload))
