"""Public eager-loading API (load, load_where, load_missing, load_many, nested paths)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from karu.db import DB
from karu.model._eager_loaders import (
    load_belongs_to,
    load_has_one_or_many,
    load_morph_many,
    load_morph_to,
    load_pivot_relation,
    load_through,
    set_rel,
)
from karu.model._helpers import resolve_db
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
    db_morphs,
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
    encrypter: Any = None,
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
        await load_belongs_to(parents, res, db, force_writer, constraint, encrypter)
    elif isinstance(d, (HasOne, HasMany, HasOneOfMany)):
        await load_has_one_or_many(parents, res, db, force_writer, constraint, encrypter)
    elif isinstance(d, (BelongsToMany, MorphToMany)):
        await load_pivot_relation(parents, res, db, force_writer, constraint, morphs, encrypter)
    elif isinstance(d, (HasOneThrough, HasManyThrough)):
        await load_through(parents, res, db, force_writer, constraint, encrypter)
    elif isinstance(d, MorphTo):
        await load_morph_to(parents, res, db, force_writer, constraint, morphs, encrypter)
    elif isinstance(d, MorphMany):
        await load_morph_many(parents, res, db, force_writer, constraint, morphs, encrypter)
    else:
        raise TypeError(f"Unsupported relationship descriptor: {type(d).__name__}")


def _is_non_empty(val: Any) -> bool:
    return bool(val) if isinstance(val, list) else val is not None


class _EagerNode:
    __slots__ = ("children", "constraints", "required")

    def __init__(self) -> None:
        self.constraints: list[Callable[[Any], Any]] = []
        self.required: bool = False
        self.children: dict[str, _EagerNode] = {}


def _combine_constraints(fns: Sequence[Callable[[Any], Any]]) -> Callable[[Any], Any] | None:
    if not fns:
        return None
    if len(fns) == 1:
        return fns[0]

    def _combined(q: Any) -> Any:
        for fn in fns:
            q = fn(q)
        return q

    return _combined


def _build_eager_tree(eager_specs: Sequence[EagerSpec]) -> dict[str, _EagerNode]:
    root: dict[str, _EagerNode] = {}
    for es in eager_specs:
        level = root
        node: _EagerNode | None = None
        for seg in es.path.split("."):
            node = level.setdefault(seg, _EagerNode())
            level = node.children
        if node is None:
            continue
        if es.constraint is not None and es.constraint not in node.constraints:
            node.constraints.append(es.constraint)
        if es.required:
            node.required = True
    return root


def _has_required(node: _EagerNode) -> bool:
    return node.required or any(_has_required(c) for c in node.children.values())


async def _run_tree[M](
    items: list[M],
    tree: dict[str, _EagerNode],
    *,
    db: DB,
    force_writer: bool,
    morphs: Mapping[str, type[Any]] | None,
    encrypter: Any = None,
) -> list[M]:
    current = list(items)
    for head, node in tree.items():
        if not current:
            break
        await _load_head(
            current, head, _combine_constraints(node.constraints), db, force_writer, morphs,
            encrypter,
        )  # fmt: skip
        child_req = any(_has_required(c) for c in node.children.values())
        if node.children:
            children = _collect_children(current, head)
            if children:
                kept = await _run_tree(
                    children, node.children, db=db, force_writer=force_writer, morphs=morphs,
                    encrypter=encrypter,
                )  # fmt: skip
                if child_req:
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
            elif node.required or child_req:
                current = []
        if node.required and not child_req:
            current = [p for p in current if _is_non_empty(getattr(p, head, None))]
    return current


async def run_eager_loads[M](
    items: list[M],
    eager_specs: Sequence[EagerSpec],
    *,
    db: DB,
    force_writer: bool = False,
    morphs: Mapping[str, type[Any]] | None = None,
    encrypter: Any = None,
) -> list[M]:
    """Execute merged batched eager loads (preserving head constraints for nested paths)."""
    if not items or not eager_specs:
        return items
    morphs = db_morphs(db, morphs)
    tree = _build_eager_tree(eager_specs)
    return await _run_tree(
        items, tree, db=db, force_writer=force_writer, morphs=morphs, encrypter=encrypter
    )


async def load_many(
    instances: Sequence[Any],
    *rels: str,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> list[Any]:
    items = list(instances)
    specs = tuple(EagerSpec(r) for r in rels)
    return await run_eager_loads(items, specs, db=resolve_db(db), morphs=morphs)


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
        items, (EagerSpec(rel, constraint=fn),), db=resolve_db(db), morphs=morphs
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


async def _load_missing_many(
    instances: Sequence[Any], rel: str, db: DB, morphs: Mapping[str, type[Any]] | None
) -> None:
    if not instances:
        return
    if "." not in rel:
        missing = [
            inst
            for inst in instances
            if rel not in getattr(inst, "_karu_loaded_relations", frozenset())
        ]
        if missing:
            await run_eager_loads(missing, (EagerSpec(rel),), db=db, morphs=morphs)
        return
    head, tail = rel.split(".", 1)
    unloaded_head: list[Any] = []
    loaded_children: list[Any] = []
    seen_ids: set[int] = set()
    for inst in instances:
        if head not in getattr(inst, "_karu_loaded_relations", frozenset()):
            unloaded_head.append(inst)
            continue
        val = getattr(inst, head, None)
        vals = val if isinstance(val, list) else (() if val is None else (val,))
        for c in vals:
            if id(c) not in seen_ids:
                seen_ids.add(id(c))
                loaded_children.append(c)
    if unloaded_head:
        await run_eager_loads(unloaded_head, (EagerSpec(rel),), db=db, morphs=morphs)
    if loaded_children:
        await _load_missing_many(loaded_children, tail, db, morphs)


async def load_missing[M](
    instance: M, *rels: str, db: DB | None = None, morphs: Mapping[str, type[Any]] | None = None
) -> M:
    """Eager-load relations not already in _karu_loaded_relations (even if loaded value is None)."""
    resolved_db = resolve_db(db)
    for rel in rels:
        await _load_missing_many([instance], rel, resolved_db, morphs)
    return instance
