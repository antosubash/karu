"""Scoped relation queries (related) and child creation (create_related)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa

from karu.db import DB
from karu.db import current as current_db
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
    MorphToMany,
    ResolvedRelation,
    class_to_morph_alias,
    get_key_value,
    resolve_keys,
    resolve_relation,
)

__all__ = ["create_related", "related"]


def _resolve_db(explicit: DB | None = None) -> DB:
    return explicit if explicit is not None else current_db()


def _scoped_pivot_query(mq: Any, parent: Any, res: ResolvedRelation, morphs: Any) -> Any:
    from karu.model.relations_exists import _ExistsSubquery

    t_tbl = mq.spec.table
    pv_tbl = sa.table(res.pivot_table or "").alias("__karu_rel_p")
    fpk, rpk, rkey = res.foreign_key or "", res.related_pivot_key or "", res.related_key or ""
    preds: list[Any] = [
        sa.column(fpk, _selectable=pv_tbl) == get_key_value(parent, res.local_key or ""),
        sa.column(rpk, _selectable=pv_tbl) == sa.literal_column(f'"{t_tbl}"."{rkey}"'),
    ]
    if res.type_column is not None:
        alias = class_to_morph_alias(res.owner_cls, morphs)
        preds.append(sa.column(res.type_column, _selectable=pv_tbl) == alias)
    stmt = sa.select(sa.literal(1)).select_from(pv_tbl).where(sa.and_(*preds))
    return mq._with_base(mq.base.where_exists(_ExistsSubquery(stmt)))


def _scoped_through_query(mq: Any, parent: Any, res: ResolvedRelation) -> Any:
    from karu.model.relations_exists import _ExistsSubquery

    if res.through_cls is None:
        raise RuntimeError(f"Through query missing through_cls for {res.name!r}.")
    th_spec = model_spec(res.through_cls)
    t_tbl = mq.spec.table
    th_tbl = sa.table(th_spec.table).alias("__karu_rel_m")
    fk1, slk, fk2 = res.first_key or "", res.second_local_key or "", res.second_key or ""
    preds: list[Any] = [
        sa.column(fk1, _selectable=th_tbl) == get_key_value(parent, res.local_key or ""),
        sa.column(slk, _selectable=th_tbl) == sa.literal_column(f'"{t_tbl}"."{fk2}"'),
    ]
    if th_spec.deleted_at_field is not None:
        del_col = th_spec.field_to_column[th_spec.deleted_at_field]
        preds.append(sa.column(del_col, _selectable=th_tbl).is_(None))
    stmt = sa.select(sa.literal(1)).select_from(th_tbl).where(sa.and_(*preds))
    return mq._with_base(mq.base.where_exists(_ExistsSubquery(stmt)))


def related(
    parent: Any,
    target_cls: type[Any] | None = None,
    *,
    relation: str | None = None,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> Any:
    """Return a ModelQuery scoped to parent's related records."""
    from karu.model.query import query as model_query

    resolved_db = _resolve_db(db)
    owner_cls = type(parent)
    rel_name, desc = resolve_relation(owner_cls, target_cls, relation=relation)
    res = resolve_keys(owner_cls, rel_name, desc)
    if res.target_cls is None:
        raise RuntimeError(f"related() requires a target model class for {res.name!r}.")
    mq = model_query(res.target_cls, db=resolved_db)

    if isinstance(desc, BelongsTo):
        return mq.where(res.local_key or "", get_key_value(parent, res.foreign_key or ""))
    if isinstance(desc, (HasOne, HasMany, HasOneOfMany)):
        mq = mq.where(res.foreign_key or "", get_key_value(parent, res.local_key or ""))
        return mq.order_by(desc.order_by, desc.direction) if isinstance(desc, HasOneOfMany) else mq
    if isinstance(desc, MorphMany):
        alias = class_to_morph_alias(owner_cls, morphs)
        return mq.where(res.type_column or "", alias).where(
            res.foreign_key or "", get_key_value(parent, res.local_key or "")
        )
    if isinstance(desc, (BelongsToMany, MorphToMany)):
        return _scoped_pivot_query(mq, parent, res, morphs)
    if isinstance(desc, (HasOneThrough, HasManyThrough)):
        return _scoped_through_query(mq, parent, res)
    raise TypeError(f"related() unsupported for {type(desc).__name__}.")


async def create_related[M](
    parent: Any,
    target_cls: type[M],
    data: Mapping[str, Any],
    *,
    relation: str | None = None,
    db: DB | None = None,
    morphs: Mapping[str, type[Any]] | None = None,
) -> M:
    """Create a child model linked to parent via HasOne/HasMany/MorphMany."""
    from karu.model.crud import create

    resolved_db = _resolve_db(db)
    owner_cls = type(parent)
    rel_name, desc = resolve_relation(owner_cls, target_cls, relation=relation)
    res = resolve_keys(owner_cls, rel_name, desc)
    payload = dict(data)
    if isinstance(desc, (HasOne, HasMany, HasOneOfMany)):
        payload[res.foreign_key or ""] = get_key_value(parent, res.local_key or "")
    elif isinstance(desc, MorphMany):
        payload[res.foreign_key or ""] = get_key_value(parent, res.local_key or "")
        payload[res.type_column or ""] = class_to_morph_alias(owner_cls, morphs)
    else:
        raise TypeError(f"create_related() unsupported for {type(desc).__name__}.")
    return await create(target_cls, payload, db=resolved_db)
