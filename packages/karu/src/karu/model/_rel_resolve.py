"""Relationship key resolution, morph map helpers, and instance key accessors."""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, get_args, get_origin

from karu._internal.scope import current_unit
from karu._internal.strings import simple_singularize
from karu.model._helpers import strip_optional
from karu.model._target_resolve import resolve_relation_target
from karu.model.meta import model_spec
from karu.strings.case import snake

__all__ = [
    "ResolvedRelation",
    "class_to_morph_alias",
    "db_morphs",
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
class ResolvedRelation:
    name: str
    desc: Any
    owner_cls: type[Any]
    target_cls: type[Any] | None
    is_many: bool
    foreign_key: str | None = None
    local_key: str | None = None
    pivot_table: str | None = None
    related_pivot_key: str | None = None
    related_key: str | None = None
    through_cls: type[Any] | None = None
    first_key: str | None = None
    second_key: str | None = None
    second_local_key: str | None = None
    type_column: str | None = None
    morph_name: str | None = None


def singularize(word: str) -> str:
    """Convert a simple plural table/word name to its singular form."""
    return simple_singularize(word)


def _singular_model(cls: type[Any]) -> str:
    return snake(cls.__name__)


def _resolve_explicit_target(owner_cls: type[Any], explicit: Any) -> type[Any]:
    if isinstance(explicit, type):
        return explicit
    if isinstance(explicit, str):
        if explicit == owner_cls.__name__:
            return owner_cls
        mod = sys.modules.get(getattr(owner_cls, "__module__", ""))
        found = getattr(mod, explicit, None) if mod is not None else None
        if isinstance(found, type):
            return found
        raise ValueError(f"Cannot resolve target {explicit!r} for {owner_cls.__name__}.")
    if callable(explicit):
        resolved = explicit()
        if isinstance(resolved, type):
            return resolved
    raise TypeError(f"Invalid target {explicit!r} on {owner_cls.__name__}.")


def _infer_target_class(owner_cls: type[Any], rel_name: str, desc: Any) -> type[Any]:
    explicit = getattr(desc, "target", None)
    if explicit is not None:
        return _resolve_explicit_target(owner_cls, explicit)
    spec = model_spec(owner_cls)
    raw = strip_optional(spec.field_types.get(rel_name))
    seq_args = get_args(raw) if get_origin(raw) in (list, tuple, set, Sequence) else ()
    candidate = strip_optional(seq_args[0]) if seq_args else raw
    if isinstance(candidate, type) and candidate is not Any:
        return candidate
    if (lazy := resolve_relation_target(owner_cls, rel_name)) is not None:
        return lazy
    raise ValueError(
        f"Cannot infer target model for {owner_cls.__name__}.{rel_name}; "
        "pass target= explicitly, or make sure the related model class is imported somewhere "
        "before first use (names imported only under TYPE_CHECKING are looked up by class name)."
    )


def resolve_relation(
    owner_cls: type[Any], target_cls: type[Any] | None = None, *, relation: str | None = None
) -> tuple[str, Any]:
    """Look up a relationship descriptor on owner_cls by name or target class."""
    from karu.model.relations import MorphTo

    spec = model_spec(owner_cls)
    if relation is not None:
        if relation not in spec.relation_fields:
            raise ValueError(f"{owner_cls.__name__} has no relationship named {relation!r}.")
        return relation, spec.relation_fields[relation]
    matches: list[tuple[str, Any]] = []
    for name, desc in spec.relation_fields.items():
        if isinstance(desc, MorphTo):
            continue
        if target_cls is None or _infer_target_class(owner_cls, name, desc) is target_cls:
            matches.append((name, desc))
    if not matches:
        tname = target_cls.__name__ if target_cls is not None else "any"
        raise ValueError(f"{owner_cls.__name__} has no relationship targeting {tname}.")
    if len(matches) > 1:
        names = ", ".join(n for n, _ in matches)
        raise ValueError(
            f"Ambiguous relationship on {owner_cls.__name__} ({names}); pass relation= explicitly."
        )
    return matches[0]


def resolve_keys(owner_cls: type[Any], rel_name: str, desc: Any) -> ResolvedRelation:
    """Resolve all table names and key columns for a relationship descriptor."""
    from karu.model.relations import (
        BelongsTo,
        BelongsToMany,
        HasMany,
        HasManyThrough,
        HasOne,
        HasOneOfMany,
        HasOneThrough,
        MorphMany,
        MorphTo,
        MorphToMany,
    )

    owner_spec = model_spec(owner_cls)
    owner_sing = _singular_model(owner_cls)
    if isinstance(desc, MorphTo):
        mname = desc.morph_name or rel_name
        return ResolvedRelation(
            name=rel_name,
            desc=desc,
            owner_cls=owner_cls,
            target_cls=None,
            is_many=False,
            foreign_key=desc.id_column or f"{mname}_id",
            type_column=desc.type_column or f"{mname}_type",
            morph_name=mname,
        )
    target_cls = _infer_target_class(owner_cls, rel_name, desc)
    target_spec = model_spec(target_cls)
    target_sing = _singular_model(target_cls)
    if isinstance(desc, BelongsTo):
        return ResolvedRelation(
            name=rel_name,
            desc=desc,
            owner_cls=owner_cls,
            target_cls=target_cls,
            is_many=False,
            foreign_key=desc.foreign_key or f"{rel_name}_id",
            local_key=desc.owner_key or target_spec.pk_column,
        )
    if isinstance(desc, (HasOne, HasMany, HasOneOfMany)):
        return ResolvedRelation(
            name=rel_name,
            desc=desc,
            owner_cls=owner_cls,
            target_cls=target_cls,
            is_many=isinstance(desc, HasMany),
            foreign_key=desc.foreign_key or f"{owner_sing}_id",
            local_key=desc.local_key or owner_spec.pk_column,
        )
    if isinstance(desc, BelongsToMany):
        pivot_tbl = desc.table or "_".join(sorted((owner_sing, target_sing)))
        return ResolvedRelation(
            name=rel_name,
            desc=desc,
            owner_cls=owner_cls,
            target_cls=target_cls,
            is_many=True,
            foreign_key=desc.foreign_pivot_key or f"{owner_sing}_id",
            local_key=desc.parent_key or owner_spec.pk_column,
            pivot_table=pivot_tbl,
            related_pivot_key=desc.related_pivot_key or f"{target_sing}_id",
            related_key=desc.related_key or target_spec.pk_column,
        )
    if isinstance(desc, (HasOneThrough, HasManyThrough)):
        through_spec = model_spec(desc.through)
        through_sing = _singular_model(desc.through)
        return ResolvedRelation(
            name=rel_name,
            desc=desc,
            owner_cls=owner_cls,
            target_cls=target_cls,
            is_many=isinstance(desc, HasManyThrough),
            local_key=desc.local_key or owner_spec.pk_column,
            through_cls=desc.through,
            first_key=desc.first_key or f"{owner_sing}_id",
            second_key=desc.second_key or f"{through_sing}_id",
            second_local_key=desc.second_local_key or through_spec.pk_column,
        )
    if isinstance(desc, MorphMany):
        if not desc.morph_name:
            raise ValueError(f"{owner_cls.__name__}.{rel_name}: MorphMany requires morph_name.")
        return ResolvedRelation(
            name=rel_name,
            desc=desc,
            owner_cls=owner_cls,
            target_cls=target_cls,
            is_many=True,
            foreign_key=desc.id_column or f"{desc.morph_name}_id",
            local_key=desc.local_key or owner_spec.pk_column,
            type_column=desc.type_column or f"{desc.morph_name}_type",
            morph_name=desc.morph_name,
        )
    if isinstance(desc, MorphToMany):
        if not desc.morph_name or not desc.table:
            raise ValueError(
                f"{owner_cls.__name__}.{rel_name}: MorphToMany requires morph_name and table."
            )
        return ResolvedRelation(
            name=rel_name,
            desc=desc,
            owner_cls=owner_cls,
            target_cls=target_cls,
            is_many=True,
            foreign_key=desc.foreign_pivot_key or f"{desc.morph_name}_id",
            local_key=owner_spec.pk_column,
            pivot_table=desc.table,
            related_pivot_key=desc.related_pivot_key or f"{target_sing}_id",
            related_key=target_spec.pk_column,
            type_column=desc.type_column or f"{desc.morph_name}_type",
            morph_name=desc.morph_name,
        )
    raise TypeError(f"Unsupported relationship descriptor: {type(desc).__name__}")


def db_morphs(
    db: Any, morphs: Mapping[str, type[Any]] | None = None
) -> Mapping[str, type[Any]] | None:
    """Prefer explicit ``morphs``, else the morph map attached to ``db`` by its ``App``.

    Lets ``db=app.db`` calls resolve morph aliases outside an active UnitScope.
    """
    return morphs if morphs is not None else getattr(db, "morphs", None)


def resolve_morph_map(morphs: Mapping[str, type[Any]] | None = None) -> Mapping[str, type[Any]]:
    if morphs is not None:
        return morphs
    unit = current_unit()
    if unit is not None and (app_morphs := getattr(unit.app, "morphs", None)):
        return app_morphs
    return {}


def class_to_morph_alias(cls: type[Any], morphs: Mapping[str, type[Any]] | None = None) -> str:
    for alias, mapped_cls in resolve_morph_map(morphs).items():
        if mapped_cls is cls:
            return alias
    return model_spec(cls).table


def morph_alias_to_class(alias: str, morphs: Mapping[str, type[Any]] | None = None) -> type[Any]:
    mapping = resolve_morph_map(morphs)
    if alias in mapping:
        return mapping[alias]
    raise ValueError(
        f"Unknown morph alias {alias!r}; register it via Options.morphs (or "
        "Registrar.morphs in a Package). Outside a request the morph map is only visible "
        "inside `async with app.scope(): ...`, or pass `morphs=` explicitly."
    )


def pivot(instance: Any) -> Any:
    """Return the hydrated pivot dict or pivot_model attached to a BelongsToMany instance."""
    return getattr(instance, "_karu_pivot", None)


def mark_loaded(instance: Any, rel_name: str) -> None:
    """Record rel_name as loaded on instance._karu_loaded_relations."""
    existing: frozenset[str] = getattr(instance, "_karu_loaded_relations", frozenset())
    object.__setattr__(instance, "_karu_loaded_relations", existing | {rel_name})


def get_key_value(instance: Any, col_name: str) -> Any:
    """Read a column value from a model instance by db column name or dataclass field name."""
    spec = model_spec(type(instance))
    return getattr(instance, spec.column_to_field.get(col_name, col_name))
