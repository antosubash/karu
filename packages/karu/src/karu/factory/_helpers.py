"""Pure helpers for Factory state, primary-key and uniqueness handling."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from typing import Any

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
    spec = getattr(type(obj), "__karu_model_spec__", None)
    return getattr(spec, "primary_key", default_pk) if spec is not None else default_pk


def _extract_pk(obj: Any, pk_name: str | None = None, *, explicit: bool = False) -> Any:
    key = _resolve_pk_name(obj, pk_name, explicit=explicit)
    return obj.get(key) if isinstance(obj, Mapping) else getattr(obj, key)


def _hashable_key(val: Any) -> Any:
    try:
        hash(val)
    except TypeError:
        return repr(val)
    return val


def _warn_counted(method: str) -> None:
    """Deprecation path: ``count(n).make()/create()`` returned a list despite being typed ``M``."""
    import warnings

    warnings.warn(
        f"Factory.{method}() after count(n) returns a list; use {method}_many() instead "
        f"(typed list[M]). The list form of {method}() will be removed.",
        DeprecationWarning,
        stacklevel=3,
    )
