"""Relationship eager-load, existence, and aggregate methods mixed into ModelQuery."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any, Self

from karu.db import DB
from karu.model._rel_agg import AggregateSpec, default_alias
from karu.model.meta import model_spec
from karu.model.relations_eager import EagerSpec
from karu.model.relations_exists import apply_has_filter, apply_where_belongs_to

__all__ = ["QueryRelationsMixin", "record_exists", "unique_exists"]


class QueryRelationsMixin:
    """Mixin adding relationship chaining methods to immutable ModelQuery."""

    __slots__ = ()

    def with_(self, *rels: str) -> Self:
        me: Any = self
        added = tuple(EagerSpec(r) for r in rels)
        return replace(me, _eager=(*me._eager, *added))

    def with_where(self, rel: str, fn: Callable[[Any], Any]) -> Self:
        me: Any = self
        return replace(me, _eager=(*me._eager, EagerSpec(rel, constraint=fn)))

    def with_required(self, rel: str) -> Self:
        me: Any = self
        mq = replace(me, _eager=(*me._eager, EagerSpec(rel, required=True)))
        return apply_has_filter(mq, rel)

    def with_required_where(self, rel: str, fn: Callable[[Any], Any]) -> Self:
        me: Any = self
        mq = replace(me, _eager=(*me._eager, EagerSpec(rel, constraint=fn, required=True)))
        return apply_has_filter(mq, rel, fn=fn)

    def has(self, rel: str) -> Self:
        me: Any = self
        return apply_has_filter(me, rel)

    def has_where(self, rel: str, fn: Callable[[Any], Any]) -> Self:
        me: Any = self
        return apply_has_filter(me, rel, fn=fn)

    def doesnt_have(self, rel: str) -> Self:
        me: Any = self
        return apply_has_filter(me, rel, negate=True)

    def doesnt_have_where(self, rel: str, fn: Callable[[Any], Any]) -> Self:
        me: Any = self
        return apply_has_filter(me, rel, fn=fn, negate=True)

    def has_count_where(
        self, rel: str, op: str, count: int, fn: Callable[[Any], Any] | None = None
    ) -> Self:
        me: Any = self
        return apply_has_filter(me, rel, op=op, count=count, fn=fn)

    def where_belongs_to(self, parent: Any, *, relation: str | None = None) -> Self:
        me: Any = self
        return apply_where_belongs_to(me, parent, relation=relation)

    def _add_agg(
        self,
        kind: str,
        rel: str,
        *,
        col: str | None = None,
        as_: str | None = None,
        fn: Callable[[Any], Any] | None = None,
    ) -> Self:
        me: Any = self
        alias = as_ or default_alias(kind, rel, col)
        spec = AggregateSpec(kind=kind, rel=rel, alias=alias, column=col, constraint=fn)
        return replace(me, _aggregates=(*me._aggregates, spec))

    def with_count(self, rel: str, *, as_: str | None = None) -> Self:
        me: Any = self
        return me._add_agg("count", rel, as_=as_)

    def with_count_where(
        self, rel: str, fn: Callable[[Any], Any], *, as_: str | None = None
    ) -> Self:
        me: Any = self
        return me._add_agg("count", rel, as_=as_, fn=fn)

    def with_sum(self, rel: str, col: str, *, as_: str | None = None) -> Self:
        me: Any = self
        return me._add_agg("sum", rel, col=col, as_=as_)

    def with_avg(self, rel: str, col: str, *, as_: str | None = None) -> Self:
        me: Any = self
        return me._add_agg("avg", rel, col=col, as_=as_)

    def with_min(self, rel: str, col: str, *, as_: str | None = None) -> Self:
        me: Any = self
        return me._add_agg("min", rel, col=col, as_=as_)

    def with_max(self, rel: str, col: str, *, as_: str | None = None) -> Self:
        me: Any = self
        return me._add_agg("max", rel, col=col, as_=as_)

    def with_exists(self, rel: str, *, as_: str | None = None) -> Self:
        me: Any = self
        return me._add_agg("exists", rel, as_=as_)


async def unique_exists(
    cls: type[Any],
    column: str,
    value: Any,
    *,
    ignore_id: Any = None,
    db: DB | None = None,
) -> bool:
    """Return True if a row with column == value already exists (optionally ignoring ignore_id)."""
    from karu.model.query import query

    spec = model_spec(cls)
    db_col = spec.field_to_column.get(column, column)
    q = query(cls, db=db).with_trashed().where(db_col, value)
    if ignore_id is not None:
        q = q.where(spec.pk_column, "!=", ignore_id)
    return await q.exists()


async def record_exists(cls: type[Any], column: str, value: Any, *, db: DB | None = None) -> bool:
    """Return True if a non-deleted row with column == value exists."""
    from karu.model.query import query

    spec = model_spec(cls)
    return await query(cls, db=db).where(spec.field_to_column.get(column, column), value).exists()
