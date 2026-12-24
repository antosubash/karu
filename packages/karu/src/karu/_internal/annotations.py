"""What a type annotation is made of, and the fields that a structured type declares."""

from __future__ import annotations

import dataclasses
import types
from collections.abc import Hashable, Iterator, Mapping
from copy import copy
from functools import lru_cache
from typing import (
    Annotated,
    Any,
    Literal,
    NotRequired,
    Required,
    TypeAliasType,
    TypeVar,
    Union,
    get_args,
    get_origin,
    get_type_hints,
    is_typeddict,
)

from pydantic import MISSING, AliasChoices, AliasGenerator, AliasPath
from pydantic.fields import FieldInfo

__all__ = [
    "InputKeys",
    "declared_fields",
    "expand_alias",
    "field_infos",
    "field_input_keys",
    "iter_types",
    "union_choices",
    "unwrap",
]

type InputKeys = tuple[str | int, ...]


def _fill_alias(alias: TypeAliasType, args: tuple[Any, ...]) -> Any:
    """Put the arguments of ``Alias[...]`` in place of the alias's own type parameters."""
    return _substitute(alias.__value__, dict(zip(alias.__type_params__, args, strict=False)))


def _substitute(tp: Any, given: Mapping[Any, Any]) -> Any:
    if isinstance(tp, TypeVar):
        return given.get(tp, Any)
    params = getattr(tp, "__parameters__", ()) if get_origin(tp) is not None else ()
    return tp[tuple(given.get(param, Any) for param in params)] if params else tp


def expand_alias(tp: Any) -> Any:
    """Return what a ``type X = ...`` alias stands for, or ``tp`` itself."""
    while True:
        if isinstance(tp, TypeAliasType):
            tp = tp.__value__
        elif isinstance(origin := get_origin(tp), TypeAliasType):
            tp = _fill_alias(origin, get_args(tp))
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
    pending: list[Any] = [annotation]
    seen: set[Any] = set()
    while pending:
        tp = pending.pop()
        # By value, because a recursive alias gives a new object each time it is expanded.
        key = tp if isinstance(tp, Hashable) else id(tp)
        if key in seen:
            continue
        seen.add(key)
        tp = expand_alias(tp)
        origin = get_origin(tp)
        if origin is None:
            yield tp
            continue
        if origin is not Annotated:
            yield origin
        if origin is not Literal:
            pending.extend(get_args(tp))


@lru_cache(maxsize=512)
def _read_fields(tp: type[Any]) -> Mapping[str, FieldInfo]:
    hints = get_type_hints(tp, include_extras=True)
    specs: dict[str, Any] = {}
    if dataclasses.is_dataclass(tp):
        specs = {spec.name: spec for spec in dataclasses.fields(tp)}
        hints = {name: hints[name] for name in specs}  # without the class variables
    config = getattr(tp, "__pydantic_config__", {})
    infos: dict[str, FieldInfo] = {}
    for name, hint in hints.items():
        while get_origin(hint) in (Required, NotRequired):
            (hint,) = get_args(hint)
        if (spec := specs.get(name)) is None:
            info = FieldInfo.from_annotation(hint)
        else:
            default = spec.default if isinstance(spec.default, FieldInfo) else spec
            info = FieldInfo.from_annotated_attribute(hint, default)
        if info.validation_alias is None and (generator := config.get("alias_generator")):
            if not isinstance(generator, AliasGenerator):
                generator = AliasGenerator(alias=generator)
            alias, info.validation_alias, _ = generator.generate_aliases(name)
            info.validation_alias = info.validation_alias or alias
        infos[name] = info
    return infos


def field_infos(tp: Any) -> Mapping[str, FieldInfo]:
    """Return the fields of a Pydantic model, dataclass or TypedDict, else ``{}``."""
    if isinstance(origin := get_origin(tp), type):  # a generic one, such as Page[int]
        given = dict(zip(getattr(origin, "__parameters__", ()), get_args(tp), strict=False))
        infos = {name: copy(info) for name, info in field_infos(origin).items()}
        for info in infos.values():
            info.annotation = _substitute(info.annotation, given)
        return infos
    if not isinstance(tp, type):
        return {}
    if fields := tp.__dict__.get("__pydantic_fields__"):  # a plain subclass has its parent's
        return fields
    if not (dataclasses.is_dataclass(tp) or is_typeddict(tp)):
        return {}
    try:
        return _read_fields(tp)
    except (NameError, TypeError):  # a forward reference that can't be resolved here
        hints = getattr(tp, "__annotations__", {})
        return {name: FieldInfo.from_annotation(hint) for name, hint in hints.items()}


def declared_fields(tp: Any) -> dict[str, Any]:
    """Return the field annotations of a Pydantic model, dataclass or TypedDict, else ``{}``."""
    fields: dict[str, Any] = {}
    for name, info in field_infos(tp).items():
        annotation: Any = info.annotation
        fields[name] = Annotated[(annotation, *info.metadata)] if info.metadata else annotation
    return fields


def field_input_keys(owner: Any, name: str) -> list[InputKeys]:
    """Return the input locations Pydantic reads a field from, in the order it tries them."""
    info = field_infos(owner).get(name)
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
