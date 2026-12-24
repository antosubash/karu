"""Pure helpers for Factory state, primary-key and uniqueness handling."""

from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Callable, Mapping
from typing import Any

from karu._internal.models import is_mapped

type StateItem = Mapping[str, Any] | Callable[..., Mapping[str, Any]]


def _apply_state(state: StateItem, idx: int, fake: Any) -> Mapping[str, Any]:
    if isinstance(state, Mapping):
        return state
    try:
        param_count = len(inspect.signature(state).parameters)
    except (TypeError, ValueError):
        return state(idx, fake)
    return state(idx) if param_count == 1 else state(idx, fake)


def _resolve_pk_name(obj: Any, pk_name: str | None = None, *, explicit: bool = False) -> str:
    default_pk = pk_name or "id"
    if isinstance(obj, Mapping) or (explicit and pk_name is not None):
        return default_pk
    if is_mapped(type(obj)):
        mapper = type(obj).__mapper__
        keys = [mapper.get_property_by_column(column).key for column in mapper.primary_key]
        return keys[0] if len(keys) == 1 else default_pk
    spec = getattr(type(obj), "__karu_model_spec__", None)
    return getattr(spec, "primary_key", default_pk) if spec is not None else default_pk


def _extract_pk(obj: Any, pk_name: str | None = None, *, explicit: bool = False) -> Any:
    key = _resolve_pk_name(obj, pk_name, explicit=explicit)
    return obj.get(key) if isinstance(obj, Mapping) else getattr(obj, key)


def _new_model(model_cls: type[Any], attrs: Mapping[str, Any]) -> Any:
    """Build a model. A SQLAlchemy model's ``__init__`` leaves out fields such as the ``id``."""
    if not is_mapped(model_cls) or not dataclasses.is_dataclass(model_cls):
        return model_cls(**attrs)
    later = {field.name for field in dataclasses.fields(model_cls) if not field.init}
    made = model_cls(**{name: value for name, value in attrs.items() if name not in later})
    for name in later & attrs.keys():
        setattr(made, name, attrs[name])
    return made


def _warn_counted(method: str) -> None:
    """Deprecation path: ``count(n).make()/create()`` returned a list despite being typed ``M``."""
    import warnings

    warnings.warn(
        f"Factory.{method}() after count(n) returns a list; use {method}_many() instead "
        f"(typed list[M]). The list form of {method}() will be removed.",
        DeprecationWarning,
        stacklevel=3,
    )
