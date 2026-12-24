"""What a type annotation is made of, and the fields that a structured type declares."""

from __future__ import annotations

import dataclasses
import types
from collections.abc import Hashable, Iterator, Mapping
from copy import copy
from functools import lru_cache, partial
from typing import (
    Annotated,
    Any,
    Literal,
    NewType,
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

from pydantic import (
    MISSING,
    AliasChoices,
    AliasGenerator,
    AliasPath,
    BaseModel,
    RootModel,
    TypeAdapter,
)
from pydantic.dataclasses import rebuild_dataclass
from pydantic.fields import FieldInfo

from karu._internal.hashable import hashable_key

__all__ = [
    "InputKeys",
    "adapter_for",
    "annotation_of",
    "config_of",
    "config_owner",
    "declared_fields",
    "expand_alias",
    "field_infos",
    "input_keys",
    "iter_types",
    "type_key",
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
    """Return what a ``type X = ...`` alias or a NewType stands for, or ``tp`` itself."""
    while True:
        if isinstance(tp, NewType):
            tp = tp.__supertype__
        elif isinstance(tp, TypeAliasType):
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
        if (key := hashable_key(tp)) in seen:
            continue
        seen.add(key)
        tp = expand_alias(tp)
        origin = get_origin(tp)
        if origin is None:
            yield tp
            if isinstance(tp, type) and issubclass(tp, RootModel):  # it is what it holds
                pending.append(field_infos(tp)["root"].annotation)
            continue
        if origin is not Annotated:
            yield origin
        if origin is not Literal:
            pending.extend(get_args(tp))


def config_owner(tp: Any, outer: Any = None) -> Any:
    """Return the type whose Pydantic config applies to ``tp`` inside ``outer``.

    A model always has its own. A TypedDict or plain dataclass without one takes the config,
    and so the alias generator, of the model around it.
    """
    origin = get_origin(tp) or tp
    has_own = hasattr(origin, "model_config") or hasattr(origin, "__pydantic_config__")
    return origin if isinstance(origin, type) and has_own else outer


def config_of(owner: Any) -> Any:
    """Return the Pydantic config that a type sets, or ``{}``."""
    return getattr(owner, "model_config", None) or getattr(owner, "__pydantic_config__", None) or {}


@lru_cache(maxsize=512)
def _read_fields(tp: type[Any], outer: Any) -> Mapping[str, FieldInfo]:
    hints = get_type_hints(tp, include_extras=True)
    specs: dict[str, Any] = {}
    defaults = getattr(tp, "_field_defaults", {})  # of a NamedTuple
    if dataclasses.is_dataclass(tp):
        specs = {spec.name: spec for spec in dataclasses.fields(tp)}
        hints = {name: hints[name] for name in specs}  # without the class variables
    config = config_of(config_owner(tp, outer))
    infos: dict[str, FieldInfo] = {}
    for name, hint in hints.items():
        while get_origin(hint) in (Required, NotRequired):
            (hint,) = get_args(hint)
        if (spec := specs.get(name)) is None:
            info = (
                FieldInfo.from_annotated_attribute(hint, defaults[name])
                if name in defaults
                else FieldInfo.from_annotation(hint)
            )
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


def _has_fields(tp: type[Any]) -> bool:
    is_named_tuple = issubclass(tp, tuple) and hasattr(tp, "_fields")
    return dataclasses.is_dataclass(tp) or is_typeddict(tp) or is_named_tuple


def field_infos(tp: Any, outer: Any = None) -> Mapping[str, FieldInfo]:
    """Return the fields of a model, dataclass, TypedDict or NamedTuple, else ``{}``.

    ``outer`` is the type around it whose config it takes, as ``config_owner`` returns it.
    """
    if isinstance(origin := get_origin(tp), type):  # a generic one, such as Page[int]
        if not _has_fields(origin):
            return {}
        given = dict(zip(getattr(origin, "__parameters__", ()), get_args(tp), strict=False))
        infos = {name: copy(info) for name, info in field_infos(origin, outer).items()}
        for info in infos.values():
            info.annotation = _substitute(info.annotation, given)
        return infos
    if not isinstance(tp, type):
        return {}
    if tp.__dict__.get("__pydantic_complete__") is False:  # it names a class defined after it
        rebuild = tp.model_rebuild if issubclass(tp, BaseModel) else partial(rebuild_dataclass, tp)
        rebuild(raise_errors=False)
    if fields := tp.__dict__.get("__pydantic_fields__"):  # a plain subclass has its parent's
        return fields
    if not _has_fields(tp):
        return {}
    try:
        return _read_fields(tp, outer)
    except (NameError, TypeError):  # a forward reference that can't be resolved here
        hints = getattr(tp, "__annotations__", {})
        return {name: FieldInfo.from_annotation(hint) for name, hint in hints.items()}


def annotation_of(info: FieldInfo) -> Any:
    """Return a field's annotation with the constraints that Pydantic took out of it."""
    annotation: Any = info.annotation
    return Annotated[(annotation, *info.metadata)] if info.metadata else annotation


def declared_fields(tp: Any) -> dict[str, Any]:
    """Return the annotations of the fields that ``field_infos`` finds, else ``{}``."""
    return {name: annotation_of(info) for name, info in field_infos(tp).items()}


def input_keys(tp: Any, name: str, info: FieldInfo, outer: Any = None) -> list[InputKeys]:
    """Return the input locations Pydantic reads a field from, in the order it tries them."""
    alias = info.validation_alias
    if alias is None:
        positions = getattr(tp, "_fields", ())  # a NamedTuple may come as a list too
        return [(name,), (positions.index(name),)] if name in positions else [(name,)]
    config = config_of(config_owner(tp, outer))
    keys: list[InputKeys] = []
    if config.get("validate_by_alias") is not False:
        for choice in alias.choices if isinstance(alias, AliasChoices) else [alias]:
            keys.append(tuple(choice.path) if isinstance(choice, AliasPath) else (choice,))
    if not keys or config.get("validate_by_name") or config.get("populate_by_name"):
        keys.append((name,))
    return keys


def type_key(tp: Any) -> Hashable:
    """Return a cache key for a type.

    ``int | str`` equals ``str | int``, but Pydantic prefers the first member that fits.
    """
    return tp if isinstance(tp, type) else (tp, repr(tp))


@lru_cache(maxsize=512)
def _cached_adapter(tp: Any, _key: Hashable) -> TypeAdapter[Any]:
    return TypeAdapter(tp)


def adapter_for(tp: Any) -> TypeAdapter[Any]:
    """Return the type's adapter, which takes Pydantic long to build for some types."""
    try:
        return _cached_adapter(tp, type_key(tp))
    except TypeError:  # unhashable annotation metadata
        return TypeAdapter(tp)
