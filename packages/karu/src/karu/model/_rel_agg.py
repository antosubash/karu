"""Batched GROUP BY relation aggregates (with_count/sum/avg/min/max/exists)."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

import sqlalchemy as sa

from karu.db import DB
from karu.db.query_clauses import _combine_wheres
from karu.db.query_reads import query_has_raw_expr
from karu.model.meta import _supports_internal_slot, model_spec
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
)

__all__ = ["AggregateSpec", "default_alias", "run_aggregates"]


@dataclass(frozen=True, slots=True)
class AggregateSpec:
    kind: str  # "count" | "exists" | "sum" | "avg" | "min" | "max"
    rel: str
    alias: str
    column: str | None = None
    constraint: Callable[[Any], Any] | None = None


def default_alias(kind: str, rel: str, col: str | None = None) -> str:
    if kind in ("count", "exists"):
        return f"{rel}_{kind}"
    return f"{rel}_{col}_{kind}"


def _default_agg_value(kind: str) -> Any:
    if kind == "count":
        return 0
    if kind == "exists":
        return False
    return None


def _build_agg_expr(kind: str, col_expr: Any) -> Any:
    if kind in ("count", "exists"):
        return sa.func.count()
    if kind == "sum":
        return sa.func.sum(col_expr)
    if kind == "avg":
        return sa.func.avg(col_expr)
    if kind == "min":
        return sa.func.min(col_expr)
    if kind == "max":
        return sa.func.max(col_expr)
    raise ValueError(f"Unsupported aggregate kind: {kind!r}")


def _dedupe(values: Sequence[Any]) -> list[Any]:
    out: list[Any] = []
    seen: set[Any] = set()
    for v in values:
        if v is not None and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _apply_agg_value(instance: Any, alias: str, value: Any, dc_field_names: set[str]) -> None:
    if _supports_internal_slot(instance, "_karu_aggregates"):
        existing = getattr(instance, "_karu_aggregates", None)
        aggs = dict(existing) if existing else {}
        aggs[alias] = value
        object.__setattr__(instance, "_karu_aggregates", aggs)
    if alias in dc_field_names:
        object.__setattr__(instance, alias, value)


async def _fetch_agg_map(
    parents: list[Any],
    spec: AggregateSpec,
    res: ResolvedRelation,
    db: DB,
    force_writer: bool,
    morphs: Mapping[str, type[Any]] | None,
) -> tuple[str, dict[Any, Any]]:
    if res.target_cls is None:
        raise RuntimeError(f"Aggregate requires a target model class for {res.name!r}.")
    t_spec = model_spec(res.target_cls)
    from karu.model.query import query as model_query

    child_mq = model_query(res.target_cls, db=db)
    if spec.constraint is not None:
        child_mq = spec.constraint(child_mq)
    eff = child_mq._effective_query()

    t_tbl = sa.table(t_spec.table).alias("__karu_agg_t")
    from_clause: Any = t_tbl
    preds: list[Any] = []
    if eff.wheres:

        class _AliasRegistry:
            def column(self, _tbl: str, name: str) -> Any:
                return sa.column(name.split(".")[-1], _selectable=t_tbl)

            def table(self, _tbl: str) -> Any:
                return t_tbl

        pred = _combine_wheres(eff.wheres, cast(Any, _AliasRegistry()), t_spec.table, db.dialect)
        if pred is not None:
            preds.append(pred)

    d = res.desc
    parent_key_col: str
    group_expr: Any
    if isinstance(d, BelongsTo):
        parent_key_col = res.foreign_key or ""
        group_expr = sa.column(res.local_key or "", _selectable=t_tbl)
    elif isinstance(d, (HasOne, HasMany, HasOneOfMany)):
        parent_key_col = res.local_key or ""
        group_expr = sa.column(res.foreign_key or "", _selectable=t_tbl)
    elif isinstance(d, MorphMany):
        parent_key_col = res.local_key or ""
        group_expr = sa.column(res.foreign_key or "", _selectable=t_tbl)
        alias_val = class_to_morph_alias(res.owner_cls, morphs)
        preds.append(sa.column(res.type_column or "", _selectable=t_tbl) == alias_val)
    elif isinstance(d, (BelongsToMany, MorphToMany)):
        pv_tbl = sa.table(res.pivot_table or "").alias("__karu_agg_p")
        fpk, rpk = res.foreign_key or "", res.related_pivot_key or ""
        parent_key_col, rkey = res.local_key or "", res.related_key or ""
        on_expr = sa.column(rpk, _selectable=pv_tbl) == sa.column(rkey, _selectable=t_tbl)
        from_clause = pv_tbl.join(t_tbl, on_expr)
        group_expr = sa.column(fpk, _selectable=pv_tbl)
        if res.type_column is not None:
            alias_val = class_to_morph_alias(res.owner_cls, morphs)
            preds.append(sa.column(res.type_column, _selectable=pv_tbl) == alias_val)
    elif isinstance(d, (HasOneThrough, HasManyThrough)):
        if res.through_cls is None:
            raise RuntimeError(f"Through aggregate missing through_cls for {res.name!r}.")
        th_spec = model_spec(res.through_cls)
        th_tbl = sa.table(th_spec.table).alias("__karu_agg_m")
        parent_key_col, fk1 = res.local_key or "", res.first_key or ""
        slk, fk2 = res.second_local_key or "", res.second_key or ""
        on_expr = sa.column(slk, _selectable=th_tbl) == sa.column(fk2, _selectable=t_tbl)
        from_clause = th_tbl.join(t_tbl, on_expr)
        group_expr = sa.column(fk1, _selectable=th_tbl)
        if th_spec.deleted_at_field is not None:
            del_col = th_spec.field_to_column[th_spec.deleted_at_field]
            preds.append(sa.column(del_col, _selectable=th_tbl).is_(None))
    else:
        raise TypeError(f"Aggregate unsupported for {type(d).__name__}.")

    keys = _dedupe([get_key_value(p, parent_key_col) for p in parents])
    if not keys:
        return parent_key_col, {}
    preds.append(db.dialect.build_in_predicate(group_expr, tuple(keys)))
    col_expr = sa.column(spec.column, _selectable=t_tbl) if spec.column else None
    agg_expr = _build_agg_expr(spec.kind, col_expr).label("__agg_val")
    stmt = (
        sa.select(group_expr.label("__grp_key"), agg_expr)
        .select_from(from_clause)
        .where(sa.and_(*preds))
        .group_by(group_expr)
    )

    async def _run(conn: Any) -> dict[Any, Any]:
        rows = (await conn.execute(stmt)).mappings().all()
        out: dict[Any, Any] = {}
        for r in rows:
            val = r["__agg_val"]
            if spec.kind == "count":
                out[r["__grp_key"]] = int(val or 0)
            elif spec.kind == "exists":
                out[r["__grp_key"]] = bool(val and int(val) > 0)
            else:
                out[r["__grp_key"]] = val
        return out

    result = await db._run_read(
        _run,
        sql_hint=str(stmt),
        force_writer=force_writer,
        retry_safe=not query_has_raw_expr(eff),
    )
    return parent_key_col, result


async def run_aggregates[M](
    items: list[M],
    agg_specs: Sequence[AggregateSpec],
    *,
    db: DB,
    force_writer: bool = False,
    morphs: Mapping[str, type[Any]] | None = None,
) -> list[M]:
    """Execute batched GROUP BY aggregate queries and attach results to items."""
    if not items or not agg_specs:
        return items
    owner_cls: Any = type(items[0])
    owner_spec = model_spec(owner_cls)
    dc_field_names = {f.name for f in dataclasses.fields(owner_cls)}
    for agg in agg_specs:
        if agg.rel not in owner_spec.relation_fields:
            raise ValueError(f"{owner_cls.__name__} has no relationship named {agg.rel!r}.")
        res = resolve_keys(owner_cls, agg.rel, owner_spec.relation_fields[agg.rel])
        parent_key_col, mapping = await _fetch_agg_map(items, agg, res, db, force_writer, morphs)
        default = _default_agg_value(agg.kind)
        for p in items:
            key = get_key_value(p, parent_key_col)
            _apply_agg_value(p, agg.alias, mapping.get(key, default), dc_field_names)
    return items
