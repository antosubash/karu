"""What a type annotation is made of, and the fields that a structured type declares."""

from __future__ import annotations

import dataclasses
import types
from collections.abc import Iterator, Mapping
from functools import lru_cache
from typing import (
    Annotated,
    Any,
    Literal,
    NotRequired,
    Required,
    TypeAliasType,
    Union,
    get_args,
    get_origin,
    get_type_hints,
    is_typeddict,
)

from pydantic import MISSING, AliasChoices, AliasPath

__all__ = [
    "InputKeys",
    "declared_fields",
    "expand_alias",
    "field_input_keys",
    "iter_types",
    "union_choices",
    "unwrap",
]

type InputKeys = tuple[str | int, ...]


def expand_alias(tp: Any) -> Any:
    """Return what a ``type X = ...`` alias stands for, or ``tp`` itself."""
    while True:
        if isinstance(tp, TypeAliasType):
            tp = tp.__value__
        elif isinstance(origin := get_origin(tp), TypeAliasType):
            tp = origin.__value__[get_args(tp)]
        else:
            return tp


def union_choices(tp: Any) -> list[Any]:
    if get_origin(tp) not in (Union, types.UnionType):
        return []
    return [arg for arg in get_args(tp) if arg is not type(None) and arg is not MISSING]


def unwrap(tp: Any) -> Any:
    """Strip aliases and Annotated / Optional / MISSING wrappers to the effective declared type."""
    while True:
        tp = expand_alias(tp)
        if get_origin(tp) is Annotated:
            tp = get_args(tp)[0]
        elif len(choices := union_choices(tp)) == 1:
            tp = choices[0]
        else:
            return tp


def iter_types(annotation: Any) -> Iterator[Any]:
    """Yield every type and ``Annotated`` marker that an annotation is made of."""
    pending, seen = [annotation], []
    while pending:
        tp = expand_alias(pending.pop())
        if any(tp is known for known in seen):
            continue
        seen.append(tp)
        origin = get_origin(tp)
        if origin is None:
            yield tp
            continue
        if origin is not Annotated:
            yield origin
        if origin is not Literal:
            pending.extend(get_args(tp))


def _pydantic_fields(tp: Any) -> Mapping[str, Any]:
    fields = getattr(tp, "__pydantic_fields__", None) if isinstance(tp, type) else None
    return fields if isinstance(fields, Mapping) else {}


@lru_cache(maxsize=512)
def _resolved_hints(tp: type[Any]) -> Mapping[str, Any]:
    hints = get_type_hints(tp, include_extras=True)
    for name, hint in hints.items():
        while get_origin(hint) in (Required, NotRequired):
            (hint,) = get_args(hint)
        hints[name] = hint
    return hints


def declared_fields(tp: Any) -> dict[str, Any]:
    """Return the field annotations of a Pydantic model, dataclass or TypedDict, else ``{}``."""
    if fields := _pydantic_fields(tp):
        return {
            name: Annotated[(info.annotation, *info.metadata)] if info.metadata else info.annotation
            for name, info in fields.items()
        }
    if not isinstance(tp, type) or not (dataclasses.is_dataclass(tp) or is_typeddict(tp)):
        return {}
    try:
        return dict(_resolved_hints(tp))
    except (NameError, TypeError):  # a forward reference that can't be resolved here
        return dict(getattr(tp, "__annotations__", {}))


def field_input_keys(owner: Any, name: str) -> list[InputKeys]:
    """Return the input locations Pydantic reads a field from, in the order it tries them."""
    info = _pydantic_fields(owner).get(name)
    alias = getattr(info, "validation_alias", None)
    if alias is None:
        return [(name,)]
    config = getattr(owner, "model_config", None) or getattr(owner, "__pydantic_config__", {})
    keys: list[InputKeys] = []
    if config.get("validate_by_alias") is not False:
        for choice in alias.choices if isinstance(alias, AliasChoices) else [alias]:
            keys.append(tuple(choice.path) if isinstance(choice, AliasPath) else (choice,))
    if not keys or config.get("validate_by_name") or config.get("populate_by_name"):
        keys.append((name,))
    return keys
