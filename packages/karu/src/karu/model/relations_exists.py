"""Existence predicates (has / doesnt_have / has_count_where / where_belongs_to)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast

import sqlalchemy as sa

from karu.db.query_clauses import _apply_binary_op, _combine_wheres
from karu.model._helpers import soft_delete_column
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
    db_morphs,
    get_key_value,
    resolve_keys,
    resolve_relation,
)

__all__ = ["apply_has_filter", "apply_where_belongs_to"]

_OP_ALIASES: dict[str, str] = {"==": "=", "<>": "!="}
_NEGATE_MAP: dict[str, tuple[str, int]] = {"<": (">=", 0), "<=": (">", 0)}


class _ExistsSubquery:
    """Adapter exposing a correlated SQLAlchemy Core SELECT to Query.where_exists()."""

    __slots__ = ("_stmt", "columns", "havings", "orders", "unions", "wheres")

    def __init__(self, stmt: Any, wheres: tuple[Any, ...] = ()) -> None:
        self._stmt = stmt
        self.columns: tuple[Any, ...] = ()
        self.orders: tuple[Any, ...] = ()
        self.wheres = wheres
        self.unions: tuple[Any, ...] = ()
        self.havings: tuple[Any, ...] = ()

    def to_select(self) -> Any:
        return self._stmt


def _normalize_count_op(op: str, count: int) -> tuple[str, int, bool]:
    norm = _OP_ALIASES.get(op.strip(), op.strip())
    if norm not in ("=", "!=", ">", ">=", "<", "<="):
        raise ValueError(f"Unsupported has_count_where operator: {op!r}")
    if norm == "=" and count == 0:
        return ">=", 1, True
    if norm == "!=" and count == 0:
        return ">=", 1, False
    if norm == "!=":
        return "=", count, True
    if norm in _NEGATE_MAP:
        pos_op, shift = _NEGATE_MAP[norm]
        return pos_op, count + shift, True
    return norm, count, False


def _build_correlated_subquery(
    owner_table: str,
    res: ResolvedRelation,
    db: Any,
    fn: Callable[[Any], Any] | None,
    count_filter: tuple[str, int] | None,
    morphs: Mapping[str, type[Any]] | None,
    *,
    remaining: tuple[str, ...] = (),
    depth: int = 0,
) -> _ExistsSubquery:
    if res.target_cls is None:
        raise RuntimeError(f"Existence predicate requires a target model class for {res.name!r}.")
    t_spec = model_spec(res.target_cls)
    from karu.model.query import query as model_query

    child_mq = model_query(res.target_cls, db=db)
    if not remaining and fn is not None:
        child_mq = fn(child_mq)
    eff = child_mq._effective_query()

    t_alias_name = f"__karu_sub_t_{depth}"
    target_alias = sa.table(t_spec.table).alias(t_alias_name)
    group_col: Any
    from_clause: Any = target_alias
    preds: list[Any] = []
    collected_wheres: tuple[Any, ...] = eff.wheres

    if eff.wheres:
        # Compile user / soft-delete constraints against target alias registry-free.
        class _AliasRegistry:
            def column(self, _tbl: str, name: str) -> Any:
                return sa.column(name.split(".")[-1], _selectable=target_alias)

            def table(self, _tbl: str) -> Any:
                return target_alias

        pred = _combine_wheres(eff.wheres, cast(Any, _AliasRegistry()), t_spec.table, db.dialect)
        if pred is not None:
            preds.append(pred)

    d = res.desc
    if isinstance(d, BelongsTo):
        fk, ok = res.foreign_key or "", res.local_key or ""
        t_col = sa.column(ok, _selectable=target_alias)
        preds.append(t_col == sa.literal_column(f'"{owner_table}"."{fk}"'))
        group_col = t_col
    elif isinstance(d, (HasOne, HasMany, HasOneOfMany)):
        fk, lk = res.foreign_key or "", res.local_key or ""
        t_col = sa.column(fk, _selectable=target_alias)
        preds.append(t_col == sa.literal_column(f'"{owner_table}"."{lk}"'))
        group_col = t_col
    elif isinstance(d, MorphMany):
        fk, lk, type_col = res.foreign_key or "", res.local_key or "", res.type_column or ""
        t_col = sa.column(fk, _selectable=target_alias)
        preds.append(t_col == sa.literal_column(f'"{owner_table}"."{lk}"'))
        alias_val = class_to_morph_alias(res.owner_cls, morphs)
        preds.append(sa.column(type_col, _selectable=target_alias) == alias_val)
        group_col = t_col
    elif isinstance(d, (BelongsToMany, MorphToMany)):
        pv_alias = sa.table(res.pivot_table or "").alias(f"__karu_sub_p_{depth}")
        fpk, rpk = res.foreign_key or "", res.related_pivot_key or ""
        pkey, rkey = res.local_key or "", res.related_key or ""
        on_expr = sa.column(rpk, _selectable=pv_alias) == sa.column(rkey, _selectable=target_alias)
        from_clause = pv_alias.join(target_alias, on_expr)
        p_col = sa.column(fpk, _selectable=pv_alias)
        preds.append(p_col == sa.literal_column(f'"{owner_table}"."{pkey}"'))
        if res.type_column is not None:
            alias_val = class_to_morph_alias(res.owner_cls, morphs)
            preds.append(sa.column(res.type_column, _selectable=pv_alias) == alias_val)
        group_col = p_col
    elif isinstance(d, (HasOneThrough, HasManyThrough)):
        if res.through_cls is None:
            raise RuntimeError(f"Through existence missing through_cls for {res.name!r}.")
        th_spec = model_spec(res.through_cls)
        th_alias = sa.table(th_spec.table).alias(f"__karu_sub_m_{depth}")
        lk, fk1 = res.local_key or "", res.first_key or ""
        slk, fk2 = res.second_local_key or "", res.second_key or ""
        on_expr = sa.column(slk, _selectable=th_alias) == sa.column(fk2, _selectable=target_alias)
        from_clause = th_alias.join(target_alias, on_expr)
        m_col = sa.column(fk1, _selectable=th_alias)
        preds.append(m_col == sa.literal_column(f'"{owner_table}"."{lk}"'))
        if (del_col := soft_delete_column(th_spec)) is not None:
            preds.append(sa.column(del_col, _selectable=th_alias).is_(None))
        group_col = m_col
    else:
        raise TypeError(f"Existence predicate unsupported for {type(d).__name__}.")

    if remaining:
        child_name, child_rest = remaining[0], remaining[1:]
        if child_name not in t_spec.relation_fields:
            raise ValueError(f"{res.target_cls.__name__} has no relationship named {child_name!r}.")
        child_res = resolve_keys(res.target_cls, child_name, t_spec.relation_fields[child_name])
        nested = _build_correlated_subquery(
            t_alias_name,
            child_res,
            db,
            fn,
            count_filter,
            morphs,
            remaining=child_rest,
            depth=depth + 1,
        )
        preds.append(sa.exists(nested.to_select()))
        collected_wheres = (*collected_wheres, *nested.wheres)

    stmt: Any = sa.select(sa.literal(1)).select_from(from_clause).where(sa.and_(*preds))
    if not remaining and count_filter is not None:
        pos_op, threshold = count_filter
        stmt = stmt.group_by(group_col).having(_apply_binary_op(sa.func.count(), pos_op, threshold))
    return _ExistsSubquery(stmt, wheres=collected_wheres)


def apply_has_filter(
    mq: Any,
    rel: str,
    *,
    op: str = ">=",
    count: int = 1,
    fn: Callable[[Any], Any] | None = None,
    negate: bool = False,
    morphs: Mapping[str, type[Any]] | None = None,
) -> Any:
    """Apply an EXISTS / NOT EXISTS (optionally count-constrained) filter on ModelQuery."""
    morphs = db_morphs(mq.db, morphs)
    parts = rel.split(".")
    head, remaining = parts[0], tuple(parts[1:])
    if head not in mq.spec.relation_fields:
        raise ValueError(f"{mq.model_cls.__name__} has no relationship named {head!r}.")
    res = resolve_keys(mq.model_cls, head, mq.spec.relation_fields[head])
    pos_op, threshold, flip = _normalize_count_op(op, count)
    should_negate = negate ^ flip
    if not should_negate and pos_op == ">=" and threshold <= 0:
        return mq
    if should_negate and pos_op == ">=" and threshold <= 0:
        return mq._with_base(mq.base.where_raw("1 = 0"))
    count_filter = None if (pos_op == ">=" and threshold == 1) else (pos_op, threshold)
    subq = _build_correlated_subquery(
        mq.spec.table, res, mq.db, fn, count_filter, morphs, remaining=remaining, depth=0
    )
    new_base = mq.base.where_not_exists(subq) if should_negate else mq.base.where_exists(subq)
    return mq._with_base(new_base)


def apply_where_belongs_to(mq: Any, parent: Any, *, relation: str | None = None) -> Any:
    """Filter ModelQuery rows belonging to parent via inferred or explicit BelongsTo."""
    rel_name, desc = resolve_relation(mq.model_cls, type(parent), relation=relation)
    if not isinstance(desc, BelongsTo):
        raise TypeError(f"{mq.model_cls.__name__}.{rel_name} is not a BelongsTo relationship.")
    res = resolve_keys(mq.model_cls, rel_name, desc)
    parent_val = get_key_value(parent, res.local_key or "")
    return mq.where(res.foreign_key or "", parent_val)
