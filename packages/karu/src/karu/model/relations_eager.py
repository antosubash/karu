"""Public eager-loading API (load, load_where, load_missing, load_many, nested paths)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from karu.db import DB
from karu.db import current as current_db
from karu.model._eager_loaders import (
    load_belongs_to,
    load_has_one_or_many,
    load_morph_many,
    load_morph_to,
    load_pivot_relation,
    load_through,
    set_rel,
)
from karu.model.meta import model_spec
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
    resolve_keys,
)

__all__ = [
    "EagerSpec",
    "load",
    "load_many",
    "load_many_where",
    "load_missing",
    "load_where",
    "run_eager_loads",
]


@dataclass(frozen=True, slots=True)
class EagerSpec:
    path: str
    constraint: Callable[[Any], Any] | None = None
    required: bool = False


def _resolve_db(explicit: DB | None = None) -> DB:
    return explicit if explicit is not None else current_db()


def _collect_children(parents: Sequence[Any], rel_name: str) -> list[Any]:
    out: list[Any] = []
    for p in parents:
        val = getattr(p, rel_name, None)
        if val is None:
            continue
        if isinstance(val, list):
            out.extend(val)
        else:
            out.append(val)
    return out


async def _load_head(
    parents: list[Any],
    head: str,
    constraint: Any,
    db: DB,
    force_writer: bool,
    morphs: Mapping[str, type[Any]] | None,
) -> None:
    if not parents:
        return
    owner_cls = type(parents[0])
    spec = model_spec(owner_cls)
    if head not in spec.relation_fields:
        raise ValueError(f"{owner_cls.__name__} has no relationship named {head!r}.")
    res = resolve_keys(owner_cls, head, spec.relation_fields[head])
    d = res.desc
    if isinstance(d, BelongsTo):
        await load_belongs_to(parents, res, db, force_writer, constraint)
    elif isinstance(d, (HasOne, HasMany, HasOneOfMany)):
        await load_has_one_or_many(parents, res, db, force_writer, constraint)
    elif isinstance(d, (BelongsToMany, MorphToMany)):
        await load_pivot_relation(parents, res, db, force_writer, constraint, morphs)
    elif isinstance(d, (HasOneThrough, HasManyThrough)):
        await load_through(parents, res, db, force_writer, constraint)
    elif isinstance(d, MorphTo):
        await load_morph_to(parents, res, db, force_writer, constraint, morphs)
    elif isinstance(d, MorphMany):
        await load_morph_many(parents, res, db, force_writer, constraint, morphs)
    else:
        raise TypeError(f"Unsupported relationship descriptor: {type(d).__name__}")


def _is_non_empty(val: Any) -> bool:
    return bool(val) if isinstance(val, list) else val is not None


async def run_eager_loads[M](
    items: list[M],
    eager_specs: Sequence[EagerSpec],
    *,
    db: DB,
    force_writer: bool = False,
    morphs: Mapping[str, type[Any]] | None = None,
) -> list[M]:
    """Execute batched eager loads (including dotted nested paths) on items."""
    if not items or not eager_specs:
        return items
    current = list(items)
    loaded_heads: set[str] = set()
    for es in eager_specs:
        if not current:
            break
        if "." in es.path:
            head, tail = es.path.split(".", 1)
            if head not in loaded_heads:
                await _load_head(current, head, None, db, force_writer, morphs)
                loaded_heads.add(head)
            children = _collect_children(current, head)
            if children:
                tail_spec = EagerSpec(tail, constraint=es.constraint, required=es.required)
                kept = await run_eager_loads(
                    children, (tail_spec,), db=db, force_writer=force_writer, morphs=morphs
                )
                if es.required:
                    kept_ids = {id(c) for c in kept}
                    new_current: list[M] = []
                    for p in current:
                        val = getattr(p, head, None)
                        if isinstance(val, list):
                            filtered = [c for c in val if id(c) in kept_ids]
                            set_rel(p, head, filtered)
                            if filtered:
                                new_current.append(p)
                        elif val is not None and id(val) in kept_ids:
                            new_current.append(p)
                    current = new_current
            elif es.required:
                current = []
        else:
            await _load_head(current, es.path, es.constraint, db, force_writer, morphs)
            if es.constraint is None:
                loaded_heads.add(es.path)
            if es.required:
                current = [p for p in current if _is_non_empty(getattr(p, es.path, None))]
    return current


async def load_many(
    instances: Sequence[Any],
    *rels: str,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> list[Any]:
    items = list(instances)
    specs = tuple(EagerSpec(r) for r in rels)
    return await run_eager_loads(items, specs, db=_resolve_db(db), morphs=morphs)


async def load_many_where(
    instances: Sequence[Any],
    rel: str,
    fn: Callable[[Any], Any],
    *,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> list[Any]:
    items = list(instances)
    return await run_eager_loads(
        items, (EagerSpec(rel, constraint=fn),), db=_resolve_db(db), morphs=morphs
    )


async def load[M](
    instance: M, *rels: str, db: DB | None = None, morphs: Mapping[str, type[Any]] | None = None
) -> M:
    await load_many([instance], *rels, db=db, morphs=morphs)
    return instance


async def load_where[M](
    instance: M,
    rel: str,
    fn: Callable[[Any], Any],
    *,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> M:
    await load_many_where([instance], rel, fn, db=db, morphs=morphs)
    return instance


async def load_missing[M](
    instance: M, *rels: str, db: DB | None = None, morphs: Mapping[str, type[Any]] | None = None
) -> M:
    """Eager-load relations not already in _karu_loaded_relations (even if loaded value is None)."""
    resolved_db = _resolve_db(db)
    for rel in rels:
        loaded: frozenset[str] = getattr(instance, "_karu_loaded_relations", frozenset())
        if "." not in rel:
            if rel in loaded:
                continue
            await run_eager_loads([instance], (EagerSpec(rel),), db=resolved_db, morphs=morphs)
            continue
        head, tail = rel.split(".", 1)
        if head not in loaded:
            await run_eager_loads([instance], (EagerSpec(rel),), db=resolved_db, morphs=morphs)
            continue
        children = _collect_children([instance], head)
        missing_children = [
            c
            for c in children
            if tail.split(".", 1)[0] not in getattr(c, "_karu_loaded_relations", frozenset())
        ]
        if missing_children:
            await run_eager_loads(
                missing_children, (EagerSpec(tail),), db=resolved_db, morphs=morphs
            )
    return instance
