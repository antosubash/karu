"""Relationship eager-load, existence, and aggregate methods mixed into ModelQuery."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from karu.db import DB
from karu.model._rel_agg import AggregateSpec, default_alias
from karu.model.meta import model_spec
from karu.model.relations_eager import EagerSpec
from karu.model.relations_exists import apply_has_filter, apply_where_belongs_to

__all__ = ["QueryRelationsMixin", "record_exists", "unique_exists"]


class QueryRelationsMixin:
    """Mixin adding relationship chaining methods to immutable ModelQuery."""

    __slots__ = ()

    def with_(self: Any, *rels: str) -> Any:
        added = tuple(EagerSpec(r) for r in rels)
        return replace(self, _eager=(*self._eager, *added))

    def with_where(self: Any, rel: str, fn: Callable[[Any], Any]) -> Any:
        return replace(self, _eager=(*self._eager, EagerSpec(rel, constraint=fn)))

    def with_required(self: Any, rel: str) -> Any:
        mq = replace(self, _eager=(*self._eager, EagerSpec(rel, required=True)))
        head = rel.split(".", 1)[0]
        return apply_has_filter(mq, head)

    def with_required_where(self: Any, rel: str, fn: Callable[[Any], Any]) -> Any:
        mq = replace(self, _eager=(*self._eager, EagerSpec(rel, constraint=fn, required=True)))
        if "." in rel:
            return apply_has_filter(mq, rel.split(".", 1)[0])
        return apply_has_filter(mq, rel, fn=fn)

    def has(self: Any, rel: str) -> Any:
        return apply_has_filter(self, rel)

    def has_where(self: Any, rel: str, fn: Callable[[Any], Any]) -> Any:
        return apply_has_filter(self, rel, fn=fn)

    def doesnt_have(self: Any, rel: str) -> Any:
        return apply_has_filter(self, rel, negate=True)

    def doesnt_have_where(self: Any, rel: str, fn: Callable[[Any], Any]) -> Any:
        return apply_has_filter(self, rel, fn=fn, negate=True)

    def has_count_where(
        self: Any, rel: str, op: str, count: int, fn: Callable[[Any], Any] | None = None
    ) -> Any:
        return apply_has_filter(self, rel, op=op, count=count, fn=fn)

    def where_belongs_to(self: Any, parent: Any, *, relation: str | None = None) -> Any:
        return apply_where_belongs_to(self, parent, relation=relation)

    def _add_agg(
        self: Any,
        kind: str,
        rel: str,
        *,
        col: str | None = None,
        as_: str | None = None,
        fn: Callable[[Any], Any] | None = None,
    ) -> Any:
        alias = as_ or default_alias(kind, rel, col)
        spec = AggregateSpec(kind=kind, rel=rel, alias=alias, column=col, constraint=fn)
        return replace(self, _aggregates=(*self._aggregates, spec))

    def with_count(self: Any, rel: str, *, as_: str | None = None) -> Any:
        return self._add_agg("count", rel, as_=as_)

    def with_count_where(
        self: Any, rel: str, fn: Callable[[Any], Any], *, as_: str | None = None
    ) -> Any:
        return self._add_agg("count", rel, as_=as_, fn=fn)

    def with_sum(self: Any, rel: str, col: str, *, as_: str | None = None) -> Any:
        return self._add_agg("sum", rel, col=col, as_=as_)

    def with_avg(self: Any, rel: str, col: str, *, as_: str | None = None) -> Any:
        return self._add_agg("avg", rel, col=col, as_=as_)

    def with_min(self: Any, rel: str, col: str, *, as_: str | None = None) -> Any:
        return self._add_agg("min", rel, col=col, as_=as_)

    def with_max(self: Any, rel: str, col: str, *, as_: str | None = None) -> Any:
        return self._add_agg("max", rel, col=col, as_=as_)

    def with_exists(self: Any, rel: str, *, as_: str | None = None) -> Any:
        return self._add_agg("exists", rel, as_=as_)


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
