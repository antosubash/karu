"""Batched relation loaders for Karu eager loading (zero N+1)."""

from __future__ import annotations

import dataclasses
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from karu.db import DB
from karu.model._eager_one_of_many import load_has_one_of_many_rows
from karu.model._helpers import dedupe_preserve_order, strip_optional
from karu.model.hydrate import hydrate_row
from karu.model.meta import _supports_internal_slot, model_spec
from karu.model.relations import (
    BelongsToMany,
    HasOneOfMany,
    ResolvedRelation,
    class_to_morph_alias,
    get_key_value,
    mark_loaded,
    morph_alias_to_class,
)

__all__ = [
    "load_belongs_to",
    "load_has_one_or_many",
    "load_morph_many",
    "load_morph_to",
    "load_pivot_relation",
    "load_through",
    "set_rel",
]


def _apply_soft_delete(q: Any, spec: Any) -> Any:
    if spec.deleted_at_field is not None:
        return q.where_null(spec.field_to_column[spec.deleted_at_field])
    return q


def _child_model_query(
    target_cls: type[Any], db: DB, force_writer: bool, fn: Any, encrypter: Any = None
) -> Any:
    from karu.model.query import query as model_query

    mq = model_query(target_cls, db=db, encrypter=encrypter)
    if force_writer:
        mq = mq.use_writer()
    return fn(mq) if fn is not None else mq


def _hydrate_pivot(
    pivot_row: Mapping[str, Any], desc: BelongsToMany, db: DB, encrypter: Any = None
) -> Any:
    if desc.pivot_model is not None:
        pm = desc.pivot_model
        if hasattr(pm, "__karu_model_spec__"):
            return hydrate_row(pm, pivot_row, db=db, encrypter=encrypter)
        if dataclasses.is_dataclass(pm):
            names = {f.name for f in dataclasses.fields(pm)}
            return pm(**{k: v for k, v in pivot_row.items() if k in names})
        return pm(**pivot_row)
    if desc.pivot_columns:
        return {c: pivot_row.get(c) for c in desc.pivot_columns}
    return None


def _attach_pivot(instance: Any, value: Any) -> None:
    if value is not None and _supports_internal_slot(instance, "_karu_pivot"):
        object.__setattr__(instance, "_karu_pivot", value)


def set_rel(parent: Any, rel_name: str, value: Any) -> None:
    object.__setattr__(parent, rel_name, value)
    mark_loaded(parent, rel_name)


def _req_cls(cls: type[Any] | None, role: str) -> type[Any]:
    if cls is None:
        raise RuntimeError(f"Expected resolved {role} class.")
    return cls


async def load_belongs_to(
    parents: list[Any],
    res: ResolvedRelation,
    db: DB,
    force_writer: bool,
    fn: Any,
    encrypter: Any = None,
) -> None:
    fk, ok = res.foreign_key or "", res.local_key or ""
    target_cls = _req_cls(res.target_cls, "target")
    keys = dedupe_preserve_order([get_key_value(p, fk) for p in parents])
    by_key: dict[Any, Any] = {}
    if keys:
        mq = _child_model_query(target_cls, db, force_writer, fn, encrypter).where_in(ok, keys)
        for item in await mq.get():
            by_key[get_key_value(item, ok)] = item
    for p in parents:
        set_rel(p, res.name, by_key.get(get_key_value(p, fk)))


async def load_has_one_or_many(
    parents: list[Any],
    res: ResolvedRelation,
    db: DB,
    force_writer: bool,
    fn: Any,
    encrypter: Any = None,
) -> None:
    fk, lk = res.foreign_key or "", res.local_key or ""
    target_cls = _req_cls(res.target_cls, "target")
    keys = dedupe_preserve_order([get_key_value(p, lk) for p in parents])
    grouped: dict[Any, list[Any]] = defaultdict(list)
    if keys:
        mq = _child_model_query(target_cls, db, force_writer, fn, encrypter).where_in(fk, keys)
        if isinstance(res.desc, HasOneOfMany):
            items = await load_has_one_of_many_rows(
                target_cls, mq, fk, res.desc, db, force_writer, encrypter
            )
        else:
            items = await mq.get()
        for item in items:
            grouped[get_key_value(item, fk)].append(item)
    for p in parents:
        bucket = grouped.get(get_key_value(p, lk), [])
        set_rel(p, res.name, list(bucket) if res.is_many else (bucket[0] if bucket else None))


async def load_pivot_relation(
    parents: list[Any],
    res: ResolvedRelation,
    db: DB,
    force_writer: bool,
    fn: Any,
    morphs: Mapping[str, type[Any]] | None,
    encrypter: Any = None,
) -> None:
    target_cls = _req_cls(res.target_cls, "target")
    fpk, rpk = res.foreign_key or "", res.related_pivot_key or ""
    pkey, rkey = res.local_key or "", res.related_key or ""
    p_keys = dedupe_preserve_order([get_key_value(p, pkey) for p in parents])
    grouped: dict[Any, list[Any]] = defaultdict(list)
    if p_keys:
        pq = db.table(res.pivot_table or "").where_in(fpk, p_keys)
        if res.type_column is not None:
            pq = pq.where(res.type_column, class_to_morph_alias(res.owner_cls, morphs))
        if force_writer:
            pq = pq.use_writer()
        pivot_rows = await pq.get()
        r_ids = dedupe_preserve_order([pr[rpk] for pr in pivot_rows])
        if r_ids:
            tq = _child_model_query(target_cls, db, force_writer, fn, encrypter).where_in(
                rkey, r_ids
            )
            raw_rows = await tq._effective_query().get()
            rows_by_key = {row[rkey]: row for row in raw_rows}
            need_pivot = isinstance(res.desc, BelongsToMany) and (
                bool(res.desc.pivot_columns) or res.desc.pivot_model is not None
            )
            cached: dict[Any, Any] = {}
            for pr in pivot_rows:
                rid = pr[rpk]
                raw = rows_by_key.get(rid)
                if raw is None:
                    continue
                if need_pivot:
                    item = hydrate_row(target_cls, raw, db=db, encrypter=encrypter)
                    _attach_pivot(item, _hydrate_pivot(pr, res.desc, db, encrypter))
                else:
                    if rid not in cached:
                        cached[rid] = hydrate_row(target_cls, raw, db=db, encrypter=encrypter)
                    item = cached[rid]
                grouped[pr[fpk]].append(item)
    for p in parents:
        set_rel(p, res.name, list(grouped.get(get_key_value(p, pkey), [])))


async def load_through(
    parents: list[Any],
    res: ResolvedRelation,
    db: DB,
    force_writer: bool,
    fn: Any,
    encrypter: Any = None,
) -> None:
    through_cls = _req_cls(res.through_cls, "through")
    target_cls = _req_cls(res.target_cls, "target")
    lk, fk1 = res.local_key or "", res.first_key or ""
    slk, fk2 = res.second_local_key or "", res.second_key or ""
    p_keys = dedupe_preserve_order([get_key_value(p, lk) for p in parents])
    grouped: dict[Any, list[Any]] = defaultdict(list)
    if p_keys:
        th_spec = model_spec(through_cls)
        th_q = _apply_soft_delete(db.table(th_spec.table).where_in(fk1, p_keys), th_spec)
        if force_writer:
            th_q = th_q.use_writer()
        th_rows = await th_q.get()
        mid_to_parents: dict[Any, list[Any]] = defaultdict(list)
        for tr in th_rows:
            mid_to_parents[tr[slk]].append(tr[fk1])
        mid_keys = dedupe_preserve_order(list(mid_to_parents.keys()))
        if mid_keys:
            tq = _child_model_query(target_cls, db, force_writer, fn, encrypter).where_in(
                fk2, mid_keys
            )
            for item in await tq.get():
                for p_id in mid_to_parents.get(get_key_value(item, fk2), ()):
                    grouped[p_id].append(item)
    for p in parents:
        bucket = grouped.get(get_key_value(p, lk), [])
        set_rel(p, res.name, list(bucket) if res.is_many else (bucket[0] if bucket else None))


def _coerce_pk(raw: Any, target_spec: Any) -> Any:
    if raw is None:
        return None
    pk_type = strip_optional(target_spec.field_types.get(target_spec.pk_field))
    if pk_type is int and not isinstance(raw, bool):
        if isinstance(raw, int):
            return raw
        try:
            return int(raw)
        except (TypeError, ValueError):
            return raw
    if pk_type is str:
        return raw if isinstance(raw, str) else str(raw)
    return raw


async def load_morph_to(
    parents: list[Any],
    res: ResolvedRelation,
    db: DB,
    force_writer: bool,
    fn: Any,
    morphs: Mapping[str, type[Any]] | None,
    encrypter: Any = None,
) -> None:
    type_col, id_col = res.type_column or "", res.foreign_key or ""
    by_alias: dict[str, list[Any]] = defaultdict(list)
    for p in parents:
        t_val, i_val = get_key_value(p, type_col), get_key_value(p, id_col)
        if t_val is not None and i_val is not None:
            by_alias[str(t_val)].append(i_val)
    resolved: dict[tuple[str, Any], Any] = {}
    target_specs: dict[str, Any] = {}
    for alias, raw_ids in by_alias.items():
        target_cls = morph_alias_to_class(alias, morphs)
        t_spec = model_spec(target_cls)
        target_specs[alias] = t_spec
        pk_col = t_spec.pk_column
        coerced_ids = dedupe_preserve_order([_coerce_pk(raw_id, t_spec) for raw_id in raw_ids])
        mq = _child_model_query(target_cls, db, force_writer, fn, encrypter).where_in(
            pk_col, coerced_ids
        )
        for item in await mq.get():
            resolved[(alias, _coerce_pk(get_key_value(item, pk_col), t_spec))] = item
    for p in parents:
        t_val, i_val = get_key_value(p, type_col), get_key_value(p, id_col)
        if t_val is not None and i_val is not None:
            alias = str(t_val)
            key: tuple[str, Any] | None = (alias, _coerce_pk(i_val, target_specs[alias]))
        else:
            key = None
        set_rel(p, res.name, resolved.get(key) if key is not None else None)


async def load_morph_many(
    parents: list[Any],
    res: ResolvedRelation,
    db: DB,
    force_writer: bool,
    fn: Any,
    morphs: Mapping[str, type[Any]] | None,
    encrypter: Any = None,
) -> None:
    target_cls = _req_cls(res.target_cls, "target")
    fk, lk, type_col = res.foreign_key or "", res.local_key or "", res.type_column or ""
    keys = dedupe_preserve_order([get_key_value(p, lk) for p in parents])
    grouped: dict[Any, list[Any]] = defaultdict(list)
    if keys:
        alias = class_to_morph_alias(res.owner_cls, morphs)
        mq = _child_model_query(target_cls, db, force_writer, fn, encrypter).where(type_col, alias)
        for item in await mq.where_in(fk, keys).get():
            grouped[get_key_value(item, fk)].append(item)
    for p in parents:
        set_rel(p, res.name, list(grouped.get(get_key_value(p, lk), [])))
