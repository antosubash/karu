"""Row hydration and insert/update dehydration with encryption, JSON, and timestamps."""

from __future__ import annotations

import dataclasses
import types
import typing
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, get_args, get_origin

from karu._internal.json import Sometimes, _UnsetType, decode_json
from karu._internal.scope import current_unit
from karu.crypt.types import Encrypted
from karu.db.types import JSON
from karu.model.meta import ModelSpec, _supports_internal_slot, model_spec
from karu.numeric.decimal import from_db as decimal_from_db
from karu.str.ids import ulid as generate_ulid
from karu.str.ids import uuid7 as generate_uuid7

__all__ = [
    "dehydrate_insert",
    "dehydrate_update",
    "hydrate_row",
]

_AGG_PREFIX = "__karu_agg_"


def _resolve_encrypter(explicit: Any = None) -> Any:
    if explicit is not None:
        return explicit
    unit = current_unit()
    if unit is None:
        return None
    return getattr(unit.app, "encrypter", None)


def _strip_optional(tp: Any) -> Any:
    if get_origin(tp) in (types.UnionType, typing.Union):
        non_none = [arg for arg in get_args(tp) if arg is not type(None)]
        if len(non_none) == 1:
            return non_none[0]
    return tp


def _is_encrypted_type(tp: Any) -> bool:
    unwrapped = _strip_optional(tp)
    return unwrapped is Encrypted or get_origin(unwrapped) is Encrypted


def _coerce_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    raise TypeError(f"Cannot coerce {type(value).__name__} to datetime.")


def _coerce_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise TypeError(f"Cannot coerce {type(value).__name__} to date.")


def _hydrate_value(
    value: Any,
    field_name: str,
    spec: ModelSpec,
    encrypter: Any,
) -> Any:
    if value is None:
        return None
    raw_type = spec.field_types.get(field_name, Any)
    target_type = _strip_optional(raw_type)

    if field_name in spec.encrypted_fields:
        if isinstance(value, Encrypted):
            return value
        if encrypter is None:
            raise ValueError(
                f"Cannot decrypt {spec.model_cls.__name__}.{field_name}: no encrypter configured."
            )
        decrypted = encrypter.decrypt_string(str(value), domain="crypt")
        return Encrypted(decrypted) if _is_encrypted_type(raw_type) else decrypted

    if field_name in spec.json_fields:
        if isinstance(value, (str, bytes)):
            return decode_json(value)
        return value

    if target_type is datetime:
        return _coerce_datetime(value)
    if target_type is date:
        return _coerce_date(value)
    if target_type is Decimal:
        return decimal_from_db(value)
    if target_type is bool:
        return bool(value)
    return value


def _default_value_for_field(cls: type[Any], field_name: str) -> Any:
    cls_any: Any = cls
    for dc_field in dataclasses.fields(cls_any):
        if dc_field.name != field_name:
            continue
        if dc_field.default is not dataclasses.MISSING:
            return dc_field.default
        if dc_field.default_factory is not dataclasses.MISSING:
            return dc_field.default_factory()
    return None


def hydrate_row[M](
    cls: type[M],
    row: Mapping[str, Any],
    *,
    db: Any = None,
    encrypter: Any = None,
) -> M:
    """Hydrate a DB mapping into a Karu model instance with type coercions and decryption."""
    spec = model_spec(cls)
    resolved_encrypter = _resolve_encrypter(encrypter)
    instance = object.__new__(cls)
    aggregates: dict[str, Any] = {}
    set_fields: set[str] = set()

    for col_name, raw_val in row.items():
        if col_name.startswith(_AGG_PREFIX):
            aggregates[col_name.removeprefix(_AGG_PREFIX)] = raw_val
            continue
        field_name = spec.column_to_field.get(col_name)
        if field_name is None:
            continue
        val = _hydrate_value(raw_val, field_name, spec, resolved_encrypter)
        object.__setattr__(instance, field_name, val)
        set_fields.add(field_name)

    cls_any: Any = cls
    for dc_field in dataclasses.fields(cls_any):
        name = dc_field.name
        if name.startswith("_karu_") or name in set_fields:
            continue
        object.__setattr__(instance, name, _default_value_for_field(cls, name))

    db_id = getattr(db, "identity", None) if db is not None else None
    for slot_name, val in (
        ("_karu_db_id", db_id),
        ("_karu_loaded_relations", frozenset()),
        ("_karu_aggregates", aggregates or None),
    ):
        if _supports_internal_slot(cls, slot_name):
            object.__setattr__(instance, slot_name, val)
    return instance


def _extract_input_mapping(data: Any, spec: ModelSpec) -> dict[str, Any]:
    if isinstance(data, Mapping):
        return dict(data)
    if dataclasses.is_dataclass(data) and not isinstance(data, type):
        out: dict[str, Any] = {}
        for dc_field in dataclasses.fields(data):
            name = dc_field.name
            if name.startswith("_karu_") or name in spec.relation_fields:
                continue
            out[name] = getattr(data, name)
        return out
    raise TypeError(f"Expected model instance, dataclass, or Mapping, got {type(data).__name__}.")


def _prepare_write_value(
    value: Any,
    field_name: str,
    spec: ModelSpec,
    encrypter: Any,
) -> Any:
    if value is None:
        return None
    if field_name in spec.encrypted_fields:
        if encrypter is None:
            raise ValueError(
                f"Cannot encrypt {spec.model_cls.__name__}.{field_name}: no encrypter configured."
            )
        plain = value.value if isinstance(value, Encrypted) else value
        return encrypter.encrypt_string(str(plain), domain="crypt")
    if field_name in spec.json_fields:
        return value.to_db_value() if isinstance(value, JSON) else JSON(value).to_db_value()
    return value


def _resolve_field_key(key: str, spec: ModelSpec) -> str | None:
    if key.startswith("_karu_") or key in spec.relation_fields:
        return None
    if key in spec.field_to_column:
        return key
    return spec.column_to_field.get(key)


def _generate_pk(spec: ModelSpec) -> str | None:
    if spec.pk_meta.uuid7:
        return generate_uuid7()
    if spec.pk_meta.ulid:
        return generate_ulid()
    return None


def dehydrate_insert(
    data: Any,
    spec: ModelSpec,
    *,
    now: datetime,
    encrypter: Any = None,
) -> dict[str, Any]:
    """Convert an instance, dataclass, or Mapping into DB columns for INSERT."""
    raw = _extract_input_mapping(data, spec)
    resolved_encrypter = _resolve_encrypter(encrypter)
    payload: dict[str, Any] = {}

    for key, val in raw.items():
        field_name = _resolve_field_key(key, spec)
        if field_name is None:
            continue
        if isinstance(val, _UnsetType):
            continue
        if isinstance(val, Sometimes):
            if not val.is_set:
                continue
            val = val.value
        if field_name == spec.pk_field and val is None and spec.pk_meta.auto_increment:
            continue
        db_col = spec.field_to_column[field_name]
        payload[db_col] = _prepare_write_value(val, field_name, spec, resolved_encrypter)

    if spec.pk_column not in payload or payload[spec.pk_column] is None:
        generated = _generate_pk(spec)
        if generated is not None:
            payload[spec.pk_column] = generated
        else:
            payload.pop(spec.pk_column, None)

    for ts_field in (spec.created_at_field, spec.updated_at_field):
        if ts_field is None:
            continue
        ts_col = spec.field_to_column[ts_field]
        if ts_col not in payload or payload[ts_col] is None:
            payload[ts_col] = now

    return payload


def dehydrate_update(
    data: Any,
    spec: ModelSpec,
    *,
    now: datetime,
    encrypter: Any = None,
) -> dict[str, Any]:
    """Convert an instance, dataclass, or Mapping into DB columns for UPDATE."""
    is_mapping = isinstance(data, Mapping)
    raw = _extract_input_mapping(data, spec)
    resolved_encrypter = _resolve_encrypter(encrypter)
    payload: dict[str, Any] = {}

    for key, val in raw.items():
        field_name = _resolve_field_key(key, spec)
        if field_name is None or field_name == spec.pk_field:
            continue
        if isinstance(val, _UnsetType):
            continue
        if isinstance(val, Sometimes):
            if not val.is_set:
                continue
            val = val.value
        db_col = spec.field_to_column[field_name]
        payload[db_col] = _prepare_write_value(val, field_name, spec, resolved_encrypter)

    if spec.updated_at_field is not None:
        ts_col = spec.field_to_column[spec.updated_at_field]
        if not is_mapping or ts_col not in payload:
            payload[ts_col] = now

    return payload
