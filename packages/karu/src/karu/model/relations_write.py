"""Writer-safe M2M pivot writes and re-exported scoped relation helpers."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from karu.db import DB
from karu.model._helpers import resolve_db
from karu.model._rel_scoped import create_related, related
from karu.model.relations import (
    BelongsToMany,
    MorphToMany,
    ResolvedRelation,
    class_to_morph_alias,
    db_morphs,
    get_key_value,
    resolve_keys,
    resolve_relation,
)

__all__ = [
    "attach",
    "attach_missing",
    "create_related",
    "detach",
    "related",
    "sync",
    "toggle",
    "update_join_row",
]


def _extract_id(item: Any, related_key: str) -> Any:
    return get_key_value(item, related_key) if hasattr(type(item), "__karu_model_spec__") else item


def _normalize_pivot_input(
    ids_or_models: Any, related_key: str, default_pivot: Mapping[str, Any] | None = None
) -> dict[Any, dict[str, Any]]:
    base = dict(default_pivot) if default_pivot else {}
    if isinstance(ids_or_models, Mapping):
        return {_extract_id(k, related_key): {**base, **dict(v)} for k, v in ids_or_models.items()}
    if isinstance(ids_or_models, Sequence) and not isinstance(ids_or_models, (str, bytes)):
        return {_extract_id(item, related_key): dict(base) for item in ids_or_models}
    return {_extract_id(ids_or_models, related_key): dict(base)}


def _resolve_pivot_rel(
    parent: Any, relation: str | None, target_cls: type[Any] | None = None
) -> ResolvedRelation:
    owner_cls = type(parent)
    rel_name, desc = resolve_relation(owner_cls, target_cls, relation=relation)
    if not isinstance(desc, (BelongsToMany, MorphToMany)):
        raise TypeError(
            f"{owner_cls.__name__}.{rel_name} is not a BelongsToMany/MorphToMany relation."
        )
    return resolve_keys(owner_cls, rel_name, desc)


def _base_pivot_query(
    db: DB, parent: Any, res: ResolvedRelation, morphs: Mapping[str, type[Any]] | None
) -> Any:
    q = db.table(res.pivot_table or "").where(
        res.foreign_key or "", get_key_value(parent, res.local_key or "")
    )
    if res.type_column is not None:
        q = q.where(res.type_column, class_to_morph_alias(res.owner_cls, morphs))
    return q


def _validate_pivot_data(data: Mapping[str, Any], res: ResolvedRelation) -> None:
    protected = {k for k in (res.foreign_key, res.related_pivot_key, res.type_column) if k}
    for k in data:
        if k in protected:
            raise ValueError(f"Cannot override relationship key column {k!r} in pivot data.")


def _pivot_row(
    parent: Any,
    rid: Any,
    extra: Mapping[str, Any],
    res: ResolvedRelation,
    morphs: Mapping[str, type[Any]] | None,
) -> dict[str, Any]:
    _validate_pivot_data(extra, res)
    row: dict[str, Any] = {
        res.foreign_key or "": get_key_value(parent, res.local_key or ""),
        res.related_pivot_key or "": rid,
        **extra,
    }
    if res.type_column is not None:
        row[res.type_column] = class_to_morph_alias(res.owner_cls, morphs)
    return row


async def _insert_grouped(db: DB, table: str, rows: Sequence[dict[str, Any]]) -> int:
    by_cols: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_cols[tuple(sorted(row.keys()))].append(row)
    total = 0
    for group in by_cols.values():
        res = await db.table(table).insert_many(group)
        total += len(group) if res.rowcount < 0 else int(res.rowcount)
    return total


async def attach(
    parent: Any,
    ids_or_models: Any,
    *,
    pivot: Mapping[str, Any] | None = None,
    relation: str | None = None,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> int:
    resolved_db = resolve_db(db)
    morphs = db_morphs(resolved_db, morphs)
    res = _resolve_pivot_rel(parent, relation)
    items = _normalize_pivot_input(ids_or_models, res.related_key or "", pivot)
    for extra in items.values():
        _validate_pivot_data(extra, res)
    rows = [_pivot_row(parent, rid, extra, res, morphs) for rid, extra in items.items()]
    return await _insert_grouped(resolved_db, res.pivot_table or "", rows) if rows else 0


async def attach_missing(
    parent: Any,
    ids_or_models: Any,
    *,
    pivot: Mapping[str, Any] | None = None,
    relation: str | None = None,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> int:
    resolved_db = resolve_db(db)
    morphs = db_morphs(resolved_db, morphs)
    res = _resolve_pivot_rel(parent, relation)
    items = _normalize_pivot_input(ids_or_models, res.related_key or "", pivot)
    for extra in items.values():
        _validate_pivot_data(extra, res)
    if not items:
        return 0
    rpk = res.related_pivot_key or ""
    existing = set(
        await _base_pivot_query(resolved_db, parent, res, morphs).use_writer().pluck(rpk)
    )
    missing = [
        _pivot_row(parent, rid, extra, res, morphs)
        for rid, extra in items.items()
        if rid not in existing
    ]
    return await _insert_grouped(resolved_db, res.pivot_table or "", missing) if missing else 0


async def detach(
    parent: Any,
    ids_or_models: Any = None,
    *,
    relation: str | None = None,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> int:
    resolved_db = resolve_db(db)
    morphs = db_morphs(resolved_db, morphs)
    res = _resolve_pivot_rel(parent, relation)
    q = _base_pivot_query(resolved_db, parent, res, morphs).use_writer()
    if ids_or_models is not None:
        items = _normalize_pivot_input(ids_or_models, res.related_key or "")
        if not items:
            return 0
        q = q.where_in(res.related_pivot_key or "", list(items.keys()))
    return await q.delete()


async def update_join_row(
    parent: Any,
    target_id_or_model: Any,
    pivot_data: Mapping[str, Any],
    *,
    relation: str | None = None,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> int:
    if not pivot_data:
        return 0
    resolved_db = resolve_db(db)
    morphs = db_morphs(resolved_db, morphs)
    res = _resolve_pivot_rel(parent, relation)
    _validate_pivot_data(pivot_data, res)
    rid = _extract_id(target_id_or_model, res.related_key or "")
    return await (
        _base_pivot_query(resolved_db, parent, res, morphs)
        .use_writer()
        .where(res.related_pivot_key or "", rid)
        .update(dict(pivot_data))
    )


async def sync(
    parent: Any,
    ids_or_models: Any,
    *,
    detaching: bool = True,
    relation: str | None = None,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> dict[str, list[Any]]:
    resolved_db = resolve_db(db)
    morphs = db_morphs(resolved_db, morphs)
    res = _resolve_pivot_rel(parent, relation)
    desired = _normalize_pivot_input(ids_or_models, res.related_key or "")
    for extra in desired.values():
        _validate_pivot_data(extra, res)
    rpk = res.related_pivot_key or ""
    existing_rows = await _base_pivot_query(resolved_db, parent, res, morphs).use_writer().get()
    existing_by_id = {r[rpk]: r for r in existing_rows}
    attached: list[Any] = []
    detached: list[Any] = []
    updated: list[Any] = []
    if detaching:
        to_detach = [rid for rid in existing_by_id if rid not in desired]
        if to_detach:
            await (
                _base_pivot_query(resolved_db, parent, res, morphs)
                .use_writer()
                .where_in(rpk, to_detach)
                .delete()
            )
            detached = to_detach
    to_attach: list[dict[str, Any]] = []
    for rid, extra in desired.items():
        if rid not in existing_by_id:
            to_attach.append(_pivot_row(parent, rid, extra, res, morphs))
            attached.append(rid)
        elif extra and any(existing_by_id[rid].get(k) != v for k, v in extra.items()):
            await (
                _base_pivot_query(resolved_db, parent, res, morphs)
                .use_writer()
                .where(rpk, rid)
                .update(extra)
            )
            updated.append(rid)
    if to_attach:
        await _insert_grouped(resolved_db, res.pivot_table or "", to_attach)
    return {"attached": attached, "detached": detached, "updated": updated}


async def toggle(
    parent: Any,
    ids_or_models: Any,
    *,
    relation: str | None = None,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> dict[str, list[Any]]:
    resolved_db = resolve_db(db)
    morphs = db_morphs(resolved_db, morphs)
    res = _resolve_pivot_rel(parent, relation)
    desired = _normalize_pivot_input(ids_or_models, res.related_key or "")
    for extra in desired.values():
        _validate_pivot_data(extra, res)
    if not desired:
        return {"attached": [], "detached": []}
    rpk = res.related_pivot_key or ""
    existing = set(
        await _base_pivot_query(resolved_db, parent, res, morphs).use_writer().pluck(rpk)
    )
    to_detach = [rid for rid in desired if rid in existing]
    to_attach = [rid for rid in desired if rid not in existing]
    if to_detach:
        await (
            _base_pivot_query(resolved_db, parent, res, morphs)
            .use_writer()
            .where_in(rpk, to_detach)
            .delete()
        )
    if to_attach:
        rows = [_pivot_row(parent, rid, desired[rid], res, morphs) for rid in to_attach]
        await _insert_grouped(resolved_db, res.pivot_table or "", rows)
    return {"attached": to_attach, "detached": to_detach}
