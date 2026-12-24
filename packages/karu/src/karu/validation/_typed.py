"""Resolve the declared type at a dotted field path and parse raw values against it."""

from __future__ import annotations

import dataclasses
import types
from collections.abc import Mapping, Sequence
from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Any, Union, get_args, get_origin, get_type_hints

from pydantic import MISSING, BaseModel, TypeAdapter
from pydantic import ValidationError as PydanticValidationError

__all__ = ["UNRESOLVED", "annotation_at_path", "db_bind_value", "parse_at_path"]

UNRESOLVED: Any = object()
_NUMERIC_SCALARS: tuple[type[Any], ...] = (int, float, Decimal)


def _unwrap(tp: Any) -> Any:
    """Strip Annotated / Optional / MISSING wrappers to the effective declared type."""
    while True:
        origin = get_origin(tp)
        if origin is Annotated:
            tp = get_args(tp)[0]
        elif origin in (Union, types.UnionType):
            declared = [a for a in get_args(tp) if a is not type(None) and a is not MISSING]
            if len(declared) != 1:
                return tp
            tp = declared[0]
        else:
            return tp


def _field_type(owner: Any, name: str) -> Any:
    if isinstance(owner, type) and issubclass(owner, BaseModel):
        fields = owner.model_fields
        info = fields.get(name) or next(
            (f for f in fields.values() if name in (f.alias, f.validation_alias)), None
        )
        return info.annotation if info is not None else UNRESOLVED
    if isinstance(owner, type) and (
        dataclasses.is_dataclass(owner) or hasattr(owner, "__annotations__")
    ):
        try:
            hints = get_type_hints(owner, include_extras=True)
        except Exception:
            return UNRESOLVED
        return hints.get(name, UNRESOLVED)
    return UNRESOLVED


def annotation_at_path(cls: Any, path: str) -> Any:
    """Return the declared annotation at a concrete dotted path ("lines.0.id"), else UNRESOLVED."""
    current: Any = cls
    for segment in path.split("."):
        current = _unwrap(current)
        origin = get_origin(current)
        args = get_args(current)
        if segment.isdigit() and origin is not None and isinstance(origin, type):
            if issubclass(origin, Mapping):
                current = args[1] if len(args) == 2 else UNRESOLVED
            elif issubclass(origin, Sequence) or origin in (list, tuple, set, frozenset):
                current = args[0] if args else UNRESOLVED
            else:
                return UNRESOLVED
        elif origin is not None and isinstance(origin, type) and issubclass(origin, Mapping):
            current = args[1] if len(args) == 2 else UNRESOLVED
        else:
            current = _field_type(current, segment)
        if current is UNRESOLVED:
            return UNRESOLVED
    return current


@lru_cache(maxsize=512)
def _adapter(tp: Any) -> TypeAdapter[Any]:
    return TypeAdapter(tp)


def parse_at_path(cls: Any, path: str, value: Any) -> Any:
    """Validate value against the declared type at path; return UNRESOLVED if impossible/invalid."""
    if cls is None or not path:
        return UNRESOLVED
    tp = annotation_at_path(cls, path)
    if tp is UNRESOLVED:
        return UNRESOLVED
    try:
        try:
            adapter = _adapter(tp)
        except TypeError:  # unhashable annotation metadata: build uncached
            adapter = TypeAdapter(tp)
    except Exception:
        return UNRESOLVED
    try:
        return adapter.validate_python(value)
    except (PydanticValidationError, TypeError, ValueError):
        return UNRESOLVED


def db_bind_value(cls: Any, path: str, value: Any) -> Any:
    """Coerce a raw form string to the declared numeric/bool type before binding it in SQL.

    Form posts deliver strings; binding ``"156"`` against a ``bigint`` column fails on
    Postgres (``operator does not exist: bigint = character varying``).
    """
    if not isinstance(value, str) or cls is None:
        return value
    tp = annotation_at_path(cls, path)
    if tp is UNRESOLVED:
        return value
    target = _unwrap(tp)
    if target is bool or (isinstance(target, type) and issubclass(target, _NUMERIC_SCALARS)):
        parsed = parse_at_path(cls, path, value)
        return value if parsed is UNRESOLVED else parsed
    return value
