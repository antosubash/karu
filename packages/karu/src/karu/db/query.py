"""Immutable SQLAlchemy Core query builder for Karu."""

from __future__ import annotations

import contextlib
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Hashable,
    Iterable,
    Sequence,
)
from dataclasses import dataclass, replace
from itertools import batched
from typing import Any, Literal
from uuid import UUID

import sqlalchemy as sa
from pydantic import MISSING

from karu.db._search_clauses import (
    coerce_vector_literal,
    normalize_fts_columns,
    validate_fts_language,
    validate_vector_metric,
)
from karu.db._where_in import in_values
from karu.db.dialect import validate_identifier
from karu.db.errors import MultipleRowsError, NotFoundError
from karu.db.query_clauses import (
    HavingClause,
    JoinClause,
    OrderClause,
    WhereClause,
    alias_expr,
    build_select_stmt,
    col_ref,
    select_aliases,
    validate_operator,
)
from karu.db.query_reads import (
    exec_aggregate,
    exec_column_aggregate,
    exec_get,
    exec_row,
    query_has_raw_expr,
)
from karu.db.query_write import QueryWriteMixin, exec_chunk
from karu.db.types import RawExpr, Vector, raw

__all__ = ["Query"]

_SENTINEL: Any = object()


@dataclass(frozen=True, slots=True)
class Query(QueryWriteMixin):
    """Immutable query builder producing a new Query instance on every chained call."""

    db: Any
    table_name: str
    columns: tuple[str | RawExpr, ...] = ()
    _distinct: bool = False
    joins: tuple[JoinClause, ...] = ()
    wheres: tuple[WhereClause, ...] = ()
    _group_by: tuple[str, ...] = ()
    havings: tuple[HavingClause, ...] = ()
    orders: tuple[OrderClause, ...] = ()
    _limit: int | None = None
    _offset: int | None = None
    _for_update: bool = False
    _force_writer: bool = False
    unions: tuple[tuple[Query, bool], ...] = ()

    def __post_init__(self) -> None:
        validate_identifier(self.table_name)

    def _clone(
        self,
        *,
        columns: Any = _SENTINEL,
        _distinct: Any = _SENTINEL,
        joins: Any = _SENTINEL,
        wheres: Any = _SENTINEL,
        _group_by: Any = _SENTINEL,
        havings: Any = _SENTINEL,
        orders: Any = _SENTINEL,
        _limit: Any = _SENTINEL,
        _offset: Any = _SENTINEL,
        _for_update: Any = _SENTINEL,
        _force_writer: Any = _SENTINEL,
        unions: Any = _SENTINEL,
    ) -> Query:
        # Chained builder calls copy every Query; dataclasses.replace() is much slower and
        # re-validates the unchanged table_name on every step.
        if type(self) is not Query:
            changes = {
                k: v
                for k, v in (
                    ("columns", columns),
                    ("_distinct", _distinct),
                    ("joins", joins),
                    ("wheres", wheres),
                    ("_group_by", _group_by),
                    ("havings", havings),
                    ("orders", orders),
                    ("_limit", _limit),
                    ("_offset", _offset),
                    ("_for_update", _for_update),
                    ("_force_writer", _force_writer),
                    ("unions", unions),
                )
                if v is not _SENTINEL
            }
            return replace(self, **changes)
        copy = object.__new__(Query)
        set_attr = object.__setattr__
        set_attr(copy, "db", self.db)
        set_attr(copy, "table_name", self.table_name)
        set_attr(copy, "columns", self.columns if columns is _SENTINEL else columns)
        set_attr(copy, "_distinct", self._distinct if _distinct is _SENTINEL else _distinct)
        set_attr(copy, "joins", self.joins if joins is _SENTINEL else joins)
        set_attr(copy, "wheres", self.wheres if wheres is _SENTINEL else wheres)
        set_attr(copy, "_group_by", self._group_by if _group_by is _SENTINEL else _group_by)
        set_attr(copy, "havings", self.havings if havings is _SENTINEL else havings)
        set_attr(copy, "orders", self.orders if orders is _SENTINEL else orders)
        set_attr(copy, "_limit", self._limit if _limit is _SENTINEL else _limit)
        set_attr(copy, "_offset", self._offset if _offset is _SENTINEL else _offset)
        set_attr(copy, "_for_update", self._for_update if _for_update is _SENTINEL else _for_update)
        set_attr(
            copy,
            "_force_writer",
            self._force_writer if _force_writer is _SENTINEL else _force_writer,
        )
        set_attr(copy, "unions", self.unions if unions is _SENTINEL else unions)
        return copy

    def _add_where(self, boolean: str, kind: str, *args: Any) -> Query:
        return self._clone(wheres=(*self.wheres, WhereClause(boolean, kind, args)))

    def select(self, *cols: str | RawExpr) -> Query:
        for c in cols:
            if isinstance(c, str) and c != "*" and not c.endswith(".*"):
                validate_identifier(c)
        return self._clone(columns=tuple(cols))

    def add_select(self, *cols: str | RawExpr) -> Query:
        return self.select(*self.columns, *cols)

    def distinct(self) -> Query:
        """Leave out repeated rows.

        Without ``select()``, an aggregate of a column covers its distinct values.
        """
        return self._clone(_distinct=True)

    def _build_where(self, boolean: str, col: str | RawExpr, op_or_val: Any, val: Any) -> Query:
        if op_or_val is _SENTINEL:
            if not isinstance(col, RawExpr):
                raise TypeError(f"where({col!r}) needs a value to compare with.")
            return self._add_where(boolean, "raw", col)
        if isinstance(col, str):
            validate_identifier(col)
        if val is _SENTINEL:
            return self._add_where(boolean, "cmp", col, "=", op_or_val)
        return self._add_where(boolean, "cmp", col, validate_operator(str(op_or_val)), val)

    def where(self, col: str | RawExpr, op_or_val: Any = _SENTINEL, val: Any = _SENTINEL) -> Query:
        return self._build_where("and", col, op_or_val, val)

    def or_where(
        self, col: str | RawExpr, op_or_val: Any = _SENTINEL, val: Any = _SENTINEL
    ) -> Query:
        return self._build_where("or", col, op_or_val, val)

    def where_eq_if(self, col: str, val: Any) -> Query:
        """Filter by ``val``, unless it is None or a form field left out of the request."""
        return self if val is None or val is MISSING else self.where(col, val)

    def where_contains(self, col: str, needle: str) -> Query:
        validate_identifier(col)
        return self._add_where("and", "contains", col, needle)

    def where_contains_if(self, col: str, needle: str | MISSING | None) -> Query:
        """Search for ``needle``, unless it is empty or a form field left out of the request."""
        if not needle or needle is MISSING:
            return self
        return self.where_contains(col, needle)

    def where_in(self, col: str, vals: Sequence[Any] | Query) -> Query:
        validate_identifier(col)
        return self._add_where("and", "in", col, in_values(vals), False)

    def where_not_in(self, col: str, vals: Sequence[Any] | Query) -> Query:
        validate_identifier(col)
        return self._add_where("and", "in", col, in_values(vals), True)

    def where_null(self, col: str) -> Query:
        validate_identifier(col)
        return self._add_where("and", "null", col)

    def where_not_null(self, col: str) -> Query:
        validate_identifier(col)
        return self._add_where("and", "not_null", col)

    def where_between(self, col: str, low: Any, high: Any) -> Query:
        validate_identifier(col)
        return self._add_where("and", "between", col, low, high)

    def where_exists(self, subquery: Query) -> Query:
        return self._add_where("and", "exists", subquery, False)

    def where_not_exists(self, subquery: Query) -> Query:
        return self._add_where("and", "exists", subquery, True)

    def where_json(self, col: str, path: str, value: Any) -> Query:
        validate_identifier(col)
        return self._add_where("and", "json", col, path, value)

    def where_date(self, col: str, value: Any) -> Query:
        validate_identifier(col)
        return self._add_where("and", "date", col, value)

    def where_full_text(
        self,
        columns: str | Sequence[str],
        query: str,
        *,
        language: str = "english",
    ) -> Query:
        cols = normalize_fts_columns(columns)
        lang = validate_fts_language(language)
        return self._add_where("and", "full_text", cols, str(query), lang)

    def where_raw(self, sql: str, params: dict[str, Any] | None = None) -> Query:
        return self._add_where("and", "raw", raw(sql, params))

    def where_expr(self, build: Callable[[Callable[[str], Any], Any], Any]) -> Query:
        """Add a SQLAlchemy condition; ``build`` gets a column lookup and the dialect."""
        return self._add_where("and", "expr", build)

    def when(self, cond: Any, fn: Callable[[Query], Query]) -> Query:
        """Apply ``fn`` when ``cond`` is truthy and not a form field left out of the request."""
        return fn(self) if cond and cond is not MISSING else self

    def _add_join(self, join_type: str, table: str, left: str, op: str, right: str) -> Query:
        validate_identifier(table)
        validate_identifier(left)
        validate_identifier(right)
        clause = JoinClause(join_type, table, left, validate_operator(op), right)
        return self._clone(joins=(*self.joins, clause))

    def join(self, table: str, left: str, op: str, right: str) -> Query:
        return self._add_join("inner", table, left, op, right)

    def left_join(self, table: str, left: str, op: str, right: str) -> Query:
        return self._add_join("left", table, left, op, right)

    def right_join(self, table: str, left: str, op: str, right: str) -> Query:
        return self._add_join("right", table, left, op, right)

    def union(self, other: Query) -> Query:
        return self._clone(unions=(*self.unions, (other, False)))

    def union_all(self, other: Query) -> Query:
        return self._clone(unions=(*self.unions, (other, True)))

    def order_by(self, col: str | RawExpr, direction: str = "asc") -> Query:
        if isinstance(col, str):
            validate_identifier(col)
        norm = direction.strip().lower()
        if norm not in ("asc", "desc"):
            raise ValueError(f"Invalid sort direction: {direction!r}")
        return self._clone(orders=(*self.orders, OrderClause(col, norm)))

    def order_by_vector_distance(
        self,
        column: str,
        vector: Sequence[float] | Vector,
        *,
        metric: Literal["cosine", "l2", "inner_product"] = "cosine",
    ) -> Query:
        validate_identifier(column)
        op = validate_vector_metric(metric)
        literal = coerce_vector_literal(vector)
        clause = OrderClause(column, "asc", vector_op=op, vector_literal=literal)
        return self._clone(orders=(*self.orders, clause))

    def latest(self, col: str = "created_at") -> Query:
        return self.order_by(col, "desc")

    def oldest(self, col: str = "created_at") -> Query:
        return self.order_by(col, "asc")

    def group_by(self, *cols: str) -> Query:
        for c in cols:
            validate_identifier(c)
        return self._clone(_group_by=(*self._group_by, *cols))

    def having(self, col: str | RawExpr, op: str | Any = _SENTINEL, val: Any = _SENTINEL) -> Query:
        """Filter groups by a column, a ``raw("... as name")`` alias or a raw expression."""
        if isinstance(col, RawExpr) and op is _SENTINEL:
            return self._clone(havings=(*self.havings, HavingClause(col)))
        if op is _SENTINEL or val is _SENTINEL:
            raise TypeError("having() needs an operator and a value.")
        if isinstance(col, str):
            validate_identifier(col)
        clause = HavingClause(col, validate_operator(str(op)), val)
        return self._clone(havings=(*self.havings, clause))

    def limit(self, n: int) -> Query:
        return self._clone(_limit=n)

    def without_limit(self) -> Query:
        return self._clone(_limit=None)

    def offset(self, n: int) -> Query:
        return self._clone(_offset=n)

    def lock_for_update(self) -> Query:
        return self._clone(_for_update=True)

    def use_writer(self) -> Query:
        return self._clone(_force_writer=True)

    def to_select(self, *, override_select: tuple[Any, ...] | None = None) -> Any:
        return build_select_stmt(self, override_select)

    async def get(self) -> list[dict[str, Any]]:
        return await exec_get(self)

    async def first(self) -> dict[str, Any] | None:
        rows = await self.limit(1).get()
        return rows[0] if rows else None

    async def sole(self) -> dict[str, Any]:
        rows = await self.limit(2).get()
        if not rows:
            raise NotFoundError(f"No row found in table {self.table_name!r}.")
        if len(rows) > 1:
            raise MultipleRowsError(f"Expected 1 row in table {self.table_name!r}, found multiple.")
        return rows[0]

    async def value(self, col: str) -> Any:
        validate_identifier(col)
        row = await self._select_only(col).first()
        return None if row is None else row.get(col.split(".")[-1])

    async def pluck(self, col: str) -> list[Any]:
        validate_identifier(col)
        key = col.split(".")[-1]
        return [row.get(key) for row in await self._select_only(col).get()]

    def _select_only(self, col: str) -> Query:
        """Select one column or alias; the other clauses keep the aliases they use."""
        if self.unions:  # the parts must keep selecting the same columns
            return self
        aliases = select_aliases(self)
        chosen = alias_expr(aliases, col)
        if isinstance(chosen, RawExpr):
            chosen = RawExpr(f'{chosen.sql} AS "{col}"', chosen.params)
        return replace(
            self,
            columns=(chosen,),
            orders=tuple(replace(o, col=alias_expr(aliases, o.col)) for o in self.orders),
            havings=tuple(replace(h, col=alias_expr(aliases, h.col)) for h in self.havings),
        )

    async def exists_each(self, col: str, values: Iterable[Any]) -> list[bool]:
        """Return, for each hashable value, whether a matching row has it in ``col``."""
        values = list(values)
        query = replace(self, orders=(), _limit=None, _offset=None, _for_update=False)
        found: dict[Any, bool] = {}
        for batch in batched(dict.fromkeys(values), 500):
            found.update(await query._exists_batch(col, batch))
        return [found[value] for value in values]

    async def _exists_batch(self, col: str, values: Sequence[Any]) -> dict[Any, bool]:
        given = [value for value in values if value is not None]
        rows = await self.where_in(col, given).distinct().pluck(col) if given else []
        seen = {row for row in rows if isinstance(row, Hashable)}
        seen |= {str(row) for row in rows if isinstance(row, UUID)}
        found = {value: value is not None and value in seen for value in values}
        # The database may call values equal that Python doesn't, such as "A" and "a", so it is
        # asked about each value that seems to be absent, unless it found none of them.
        unsure = [val for val in values if val is None or (rows and not found[val])]
        if unsure:
            matches = (replace(self.where(col, value), _limit=1) for value in unsure)
            checks = [match.to_select(override_select=(sa.literal(1),)) for match in matches]
            labelled = [check.exists().label(f"v{idx}") for idx, check in enumerate(checks)]
            found.update(zip(unsure, await exec_row(self, sa.select(*labelled)), strict=True))
        return {value: bool(answer) for value, answer in found.items()}

    @property
    def _needs_subquery(self) -> bool:
        """True when the select list decides which rows there are, so it can't be replaced."""
        return bool(self._distinct or self._group_by or self.havings or self.unions)

    def _select_over(self, expr: Callable[[Any], Any]) -> Any:
        """Select an expression over this query's rows; ``expr`` gets the subquery, if needed."""
        if not self._needs_subquery:
            return self.to_select(override_select=(expr(None),))
        inner = (self if self.columns else self.select(*self._group_by)).to_select().subquery()
        return sa.select(expr(inner)).select_from(inner)

    def _output_column(self, col: str, inner: Any) -> Any:
        """Return ``col`` as a column of ``inner``, the subquery with this query's rows."""
        aliases = select_aliases(self)
        if col in aliases:
            return aliases[col].ref
        own, bare = f"{self.table_name}.", col.split(".")[-1]
        names = [c for c in self.columns or self._group_by if isinstance(c, str)]
        if not names or any(c.endswith("*") for c in names):
            return sa.column(bare)
        full = [c if "." in c else own + c for c in names]
        if (col if "." in col else own + col) not in full:
            raise ValueError(f"Select {col!r} to aggregate it over a distinct or grouped query.")
        if sum(c.endswith(f".{bare}") for c in full) == 1:
            return sa.column(bare)
        # Two tables have the name, so the subquery renamed one of them.
        return inner.corresponding_column(self.db.registry.column(self.table_name, col))

    async def exists(self) -> bool:
        one = replace(
            self, _limit=1, orders=(), _for_update=self._for_update and not self._needs_subquery
        )
        return await exec_aggregate(self, one._select_over(lambda _: sa.literal(1))) is not None

    async def _aggregate(self, fn: Any, col: str = "*") -> Any:
        rows = replace(
            self,
            _limit=None,
            _offset=None,
            orders=(),
            _for_update=False,
            _force_writer=self._force_writer or self._for_update,
        )
        if col == "*":
            return await exec_aggregate(rows, rows._select_over(lambda _: fn()))
        validate_identifier(col)
        if self._distinct and not (self.columns or self._group_by or self.unions):
            rows = rows.select(col)

        def build(is_decimal: bool) -> Any:
            def expr(inner: Any) -> Any:
                if inner is None:
                    column = col_ref(self.db.registry, self.table_name, col)
                else:
                    column = rows._output_column(col, inner)
                if is_decimal:
                    column = sa.type_coerce(column, sa.Numeric(asdecimal=False))
                return fn(column)

            return rows._select_over(expr)

        return await exec_column_aggregate(rows, col, build)

    async def count(self, col: str = "*") -> int:
        return int(await self._aggregate(sa.func.count, col) or 0)

    async def sum(self, col: str) -> Any:
        return await self._aggregate(sa.func.sum, col)

    async def avg(self, col: str) -> Any:
        return await self._aggregate(sa.func.avg, col)

    async def min(self, col: str) -> Any:
        return await self._aggregate(sa.func.min, col)

    async def max(self, col: str) -> Any:
        return await self._aggregate(sa.func.max, col)

    async def chunk(
        self, size: int, fn: Callable[[list[dict[str, Any]]], Awaitable[Any] | Any]
    ) -> None:
        await exec_chunk(self, size, fn)

    @contextlib.asynccontextmanager
    async def cursor(self) -> AsyncGenerator[AsyncIterator[dict[str, Any]]]:
        async with self.db.cursor(
            self.to_select(),
            force_writer=self._force_writer,
            retry_safe=not query_has_raw_expr(self),
        ) as it:
            yield it
