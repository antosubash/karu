"""Relationship descriptors and re-exported resolution/morph/pivot helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from karu.model._rel_resolve import (
    ResolvedRelation,
    class_to_morph_alias,
    get_key_value,
    mark_loaded,
    morph_alias_to_class,
    pivot,
    resolve_keys,
    resolve_morph_map,
    resolve_relation,
    singularize,
)

__all__ = [
    "BelongsTo",
    "BelongsToMany",
    "HasMany",
    "HasManyThrough",
    "HasOne",
    "HasOneOfMany",
    "HasOneThrough",
    "MorphMany",
    "MorphTo",
    "MorphToMany",
    "ResolvedRelation",
    "class_to_morph_alias",
    "get_key_value",
    "mark_loaded",
    "morph_alias_to_class",
    "pivot",
    "resolve_keys",
    "resolve_morph_map",
    "resolve_relation",
    "singularize",
]


@dataclass(frozen=True, slots=True)
class BelongsTo:
    target: type[Any] | None = None
    foreign_key: str | None = None
    owner_key: str | None = None
    __karu_relation__: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class HasOne:
    target: type[Any] | None = None
    foreign_key: str | None = None
    local_key: str | None = None
    __karu_relation__: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class HasMany:
    target: type[Any] | None = None
    foreign_key: str | None = None
    local_key: str | None = None
    __karu_relation__: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class BelongsToMany:
    target: type[Any] | None = None
    table: str | None = None
    foreign_pivot_key: str | None = None
    related_pivot_key: str | None = None
    parent_key: str | None = None
    related_key: str | None = None
    pivot_columns: tuple[str, ...] = ()
    pivot_model: type[Any] | None = None
    __karu_relation__: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class HasOneOfMany:
    target: type[Any] | None = None
    foreign_key: str | None = None
    local_key: str | None = None
    order_by: str = "id"
    direction: str = "desc"
    __karu_relation__: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class HasOneThrough:
    target: type[Any]
    through: type[Any]
    first_key: str | None = None
    second_key: str | None = None
    local_key: str | None = None
    second_local_key: str | None = None
    __karu_relation__: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class HasManyThrough:
    target: type[Any]
    through: type[Any]
    first_key: str | None = None
    second_key: str | None = None
    local_key: str | None = None
    second_local_key: str | None = None
    __karu_relation__: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class MorphTo:
    morph_name: str | None = None
    type_column: str | None = None
    id_column: str | None = None
    __karu_relation__: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class MorphMany:
    target: type[Any] | None = None
    morph_name: str = ""
    type_column: str | None = None
    id_column: str | None = None
    local_key: str | None = None
    __karu_relation__: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class MorphToMany:
    target: type[Any] | None = None
    morph_name: str = ""
    table: str = ""
    foreign_pivot_key: str | None = None
    related_pivot_key: str | None = None
    type_column: str | None = None
    __karu_relation__: ClassVar[bool] = True
