"""Immutable query clauses, operator validation, and SQLAlchemy Core SELECT compilation."""

from __future__ import annotations

import operator
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from types import MappingProxyType
from typing import Any, NamedTuple

import sqlalchemy as sa
from sqlalchemy.sql.elements import ColumnElement, Grouping

from karu.db._search_clauses import compile_full_text_clause, compile_vector_order
from karu.db._where_in import compile_in
from karu.db.dialect import Dialect, raw_bind_type, validate_identifier
from karu.db.errors import InvalidIdentifierError
from karu.db.registry import TableRegistry
from karu.db.types import RawExpr, to_db_value

__all__ = [
    "HavingClause",
    "JoinClause",
    "OrderClause",
    "SelectAlias",
    "WhereClause",
    "alias_expr",
    "bind_value",
    "build_select_stmt",
    "col_ref",
    "escape_like",
    "raw_condition",
    "raw_text",
    "select_aliases",
    "validate_operator",
]


def bind_value(val: Any, *, raw: bool = False) -> Any:
    """Return ``val`` as a bind without a type, so the column decides how it is read.

    SQLAlchemy would otherwise cast strings to VARCHAR on PostgreSQL, which can't be compared with
    uuid or integer columns, and write datetimes in another format on SQLite. ``raw`` is for a
    comparison with raw SQL instead of a column.
    """
    if val is None or isinstance(val, sa.ClauseElement):
        return val
    type_ = (raw_bind_type(val) if raw else None) or sa.types.NULLTYPE
    return sa.bindparam("karu_p", to_db_value(val), unique=True, type_=type_)


def raw_text(expr: RawExpr) -> sa.TextClause:
    """Compile raw SQL. Its parameters are renamed, as another fragment may use the same names."""
    return sa.text(expr.sql).bindparams(
        *(
            sa.bindparam(key, to_db_value(val), unique=True, type_=raw_bind_type(val))
            for key, val in expr.params.items()
        )
    )


_OPERATORS: Mapping[str, Callable[[Any, Any], Any]] = MappingProxyType(
    {
        "=": operator.eq,
        "!=": operator.ne,
        "<>": operator.ne,
        "<": operator.lt,
        "<=": operator.le,
        ">": operator.gt,
        ">=": operator.ge,
        "like": lambda left, val: left.like(val, escape="\\"),
        "ilike": lambda left, val: left.ilike(val, escape="\\"),
    }
)


def validate_operator(op: str) -> str:
    """Validate a SQL comparison operator against the explicit allowlist."""
    normalized = op.strip().lower()
    if normalized not in _OPERATORS:
        raise InvalidIdentifierError(f"Unsupported SQL comparison operator: {op!r}")
    return normalized


def escape_like(needle: str) -> str:
    """Escape LIKE wildcard characters using backslash."""
    return needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def col_ref(
    registry: TableRegistry,
    table_name: str,
    name: str | RawExpr,
) -> Any:
    """Resolve a column name, 'table.*', '*', or RawExpr to a SQLAlchemy element."""
    if isinstance(name, RawExpr):
        return raw_text(name)
    if name == "*":
        return sa.literal_column("*")
    if name.endswith(".*"):
        tbl = name[:-2]
        validate_identifier(tbl)
        return sa.literal_column(f"{tbl}.*")
    return registry.column(table_name, name)


@dataclass(frozen=True, slots=True)
class JoinClause:
    join_type: str  # "inner" | "left" | "right"
    table: str
    left: str
    op: str
    right: str


@dataclass(frozen=True, slots=True)
class OrderClause:
    col: str | RawExpr
    direction: str  # "asc" | "desc"
    vector_op: str | None = None
    vector_literal: str | None = None


@dataclass(frozen=True, slots=True)
class WhereClause:
    boolean: str  # "and" | "or"
    kind: str
    args: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class HavingClause:
    col: str | RawExpr
    op: str = ""  # empty when ``col`` is a whole raw condition
    val: Any = None


def raw_condition(expr: RawExpr) -> ColumnElement[Any]:
    """Compile raw SQL in parentheses, so an OR inside it can't escape the other conditions."""
    end = "\n" if "--" in expr.sql else ""  # a comment would swallow the parenthesis
    return Grouping(raw_text(RawExpr(expr.sql + end, expr.params)))


def _apply_binary_op(left: Any, op: str, val: Any) -> ColumnElement[bool]:
    return _OPERATORS[op](left, val)


def _compare(
    registry: TableRegistry, table_name: str, col: str | RawExpr, op: str, val: Any
) -> ColumnElement[bool]:
    is_raw = isinstance(col, RawExpr)
    left = raw_condition(col) if isinstance(col, RawExpr) else col_ref(registry, table_name, col)
    return _apply_binary_op(left, op, bind_value(val, raw=is_raw))


def _compile_where_clause(
    clause: WhereClause,
    registry: TableRegistry,
    table_name: str,
    dialect: Dialect,
) -> Any:
    kind = clause.kind
    args = clause.args
    if kind == "cmp":
        col, op, val = args
        return _compare(registry, table_name, col, op, val)
    if kind == "in":
        col, vals, negate = args
        ref = col_ref(registry, table_name, col)
        return compile_in(ref, vals, negate, dialect)
    if kind == "null":
        (col,) = args
        return col_ref(registry, table_name, col).is_(None)
    if kind == "not_null":
        (col,) = args
        return col_ref(registry, table_name, col).is_not(None)
    if kind == "between":
        col, low, high = args
        return col_ref(registry, table_name, col).between(
            bind_value(low),
            bind_value(high),
        )
    if kind == "contains":
        col, needle = args
        pattern = f"%{escape_like(needle)}%"
        return col_ref(registry, table_name, col).ilike(pattern, escape="\\")
    if kind == "exists":
        subq, negate = args
        pred = sa.exists(subq.to_select())
        return sa.not_(pred) if negate else pred
    if kind == "json":
        col, path, value = args
        expr = dialect.build_json_extract(col_ref(registry, table_name, col), path)
        if dialect.name == "postgresql" and value is not None:
            if isinstance(value, bool):
                cmp_val: Any = "true" if value else "false"
            else:
                cmp_val = str(value)
        else:
            cmp_val = value
        return expr == cmp_val
    if kind == "date":
        col, value = args
        if isinstance(value, datetime):
            date_val = value.date()
        elif isinstance(value, date):
            date_val = value
        else:
            date_val = date.fromisoformat(str(value))
        if dialect.name == "postgresql":
            bp = sa.bindparam("karu_date", value=date_val, type_=sa.Date(), unique=True)
        else:
            bp = sa.bindparam(
                "karu_date", value=date_val.isoformat(), type_=sa.String(), unique=True
            )
        return sa.func.date(col_ref(registry, table_name, col)) == bp
    if kind == "full_text":
        cols, query_text, language = args
        return compile_full_text_clause(
            registry=registry,
            table_name=table_name,
            dialect=dialect,
            columns=cols,
            query=query_text,
            language=language,
            col_ref_fn=col_ref,
            escape_like_fn=escape_like,
        )
    if kind == "raw":
        (expr,) = args
        return raw_condition(expr)
    raise ValueError(f"Unknown where clause kind: {kind!r}")


def _combine_wheres(
    wheres: tuple[WhereClause, ...],
    registry: TableRegistry,
    table_name: str,
    dialect: Dialect,
) -> ColumnElement[bool] | None:
    acc: ColumnElement[bool] | None = None
    for clause in wheres:
        pred = _compile_where_clause(clause, registry, table_name, dialect)
        if acc is None:
            acc = pred
        elif clause.boolean == "or":
            acc = sa.or_(acc, pred)
        else:
            acc = sa.and_(acc, pred)
    return acc


_ALIASED = re.compile(r"(?is)^(?P<expr>.+)\s+as\s+(?P<spelled>\"?(?P<name>[a-z_]\w*)\"?)\s*$")


class SelectAlias(NamedTuple):
    """A ``raw("... as name")`` in the select list."""

    name: str
    expr: RawExpr
    ref: ColumnElement[Any]  # quoted only where the raw SQL quotes it, as PostgreSQL folds case


def _alias_of(col: str | RawExpr) -> SelectAlias | None:
    match = _ALIASED.match(col.sql) if isinstance(col, RawExpr) else None
    if match is None or not isinstance(col, RawExpr):
        return None
    expr = RawExpr(match["expr"], col.params)
    return SelectAlias(match["name"], expr, sa.literal_column(match["spelled"]))


def select_aliases(query: Any) -> dict[str, SelectAlias]:
    return {found.name: found for col in query.columns if (found := _alias_of(col))}


def alias_expr(aliases: Mapping[str, SelectAlias], col: str | RawExpr) -> str | RawExpr:
    """Return the expression ``col`` is an alias for, or ``col`` itself."""
    return aliases[col].expr if isinstance(col, str) and col in aliases else col


def _from_clause(query: Any) -> Any:
    registry, table = query.db.registry, query.table_name
    from_clause: Any = registry.table(table)
    for j in query.joins:
        right_tbl = registry.table(j.table)
        on_expr = _apply_binary_op(
            registry.column(table, j.left), j.op, registry.column(j.table, j.right)
        )
        if j.join_type == "right":
            from_clause = right_tbl.join(from_clause, on_expr, isouter=True)
        else:
            from_clause = from_clause.join(right_tbl, on_expr, isouter=j.join_type == "left")
    return from_clause


def _having_exprs(query: Any) -> list[Any]:
    registry = query.db.registry
    aliases = select_aliases(query)
    exprs: list[Any] = []
    for h in query.havings:
        # PostgreSQL has no aliases in HAVING, so an alias stands for its expression.
        col = alias_expr(aliases, h.col)
        if isinstance(col, RawExpr) and not h.op:
            exprs.append(raw_condition(col))
        else:
            exprs.append(_compare(registry, query.table_name, col, h.op, h.val))
    return exprs


def _order_exprs(query: Any, ref: Callable[[str | RawExpr], Any]) -> list[Any]:
    exprs: list[Any] = []
    for o in query.orders:
        if o.vector_op is not None and o.vector_literal is not None:
            exprs.append(
                compile_vector_order(
                    dialect=query.db.dialect,
                    col_expr=ref(o.col),
                    vector_op=o.vector_op,
                    vector_literal=o.vector_literal,
                )
            )
        else:
            exprs.append(sa.desc(ref(o.col)) if o.direction == "desc" else sa.asc(ref(o.col)))
    return exprs


def _order_and_limit(stmt: Any, query: Any, ref: Callable[[str | RawExpr], Any]) -> Any:
    if query.orders:
        stmt = stmt.order_by(*_order_exprs(query, ref))
    if query._limit is not None:
        stmt = stmt.limit(query._limit)
    if query._offset is not None:
        stmt = stmt.offset(query._offset)
    return stmt


def _has_star(columns: tuple[str | RawExpr, ...]) -> bool:
    return any(isinstance(col, str) and col.endswith("*") for col in columns)


def _may_hold_several(col: str | RawExpr) -> bool:
    sql = col.sql if isinstance(col, RawExpr) else col
    return sql.rstrip().endswith("*") or any(mark in sql for mark in (",", "/*", "--"))


def _derived(stmt: Any, columns: tuple[Any, ...]) -> Any:
    """Select ``columns`` from a subquery. SQLAlchemy counts them when it combines a union."""
    inner = stmt.subquery()
    if not columns or _has_star(columns):
        return sa.select(sa.literal_column("*")).select_from(inner)
    if not any(isinstance(col, RawExpr) for col in columns):
        return sa.select(*inner.c)  # by position, as two tables may share a name
    names = [_alias_of(col) if isinstance(col, RawExpr) else col.split(".")[-1] for col in columns]
    listed = [sa.column(n) if isinstance(n, str) else n.ref for n in names if n is not None]
    if len({str(col) for col in listed}) < len(columns):
        raise ValueError("Give each selected column its own name to combine it in a union.")
    return sa.select(*listed).select_from(inner)


def _union_stmt(first: Any, query: Any) -> Any:
    """Combine left to right. Arms that need parentheses become subqueries, as SQLite has none."""

    def combine(parts: list[Any], keep_all: bool) -> Any:
        return sa.union_all(*parts) if keep_all else sa.union(*parts)

    arms = [(first, query.columns, False)]
    for other, _ in query.unions:
        nested = other.unions or other.orders or other._limit is not None or other._offset
        arms.append((other.to_select(), other.columns, bool(nested or other._for_update)))
    modes = [keep_all for _, keep_all in query.unions]
    if len(set(modes)) > 1 or any(nested for *_, nested in arms):
        # Also those with "*", which _derived() reports as the only column.
        stmts = [
            _derived(stmt, columns) if nested or _has_star(columns) else stmt
            for stmt, columns, nested in arms
        ]
    else:
        stmts = [stmt for stmt, *_ in arms]
    parts, current = stmts[:1], modes[0]
    for stmt, keep_all in zip(stmts[1:], modes, strict=True):
        if keep_all is not current:
            parts, current = [_derived(combine(parts, current), query.columns)], keep_all
        parts.append(stmt)
    return combine(parts, current)


def build_select_stmt(query: Any, override_select: tuple[Any, ...] | None = None) -> Any:
    """Compile immutable query state into a SQLAlchemy Core Select or CompoundSelect."""
    registry, dialect, table_name = query.db.registry, query.db.dialect, query.table_name

    def ref(name: str | RawExpr) -> Any:
        return col_ref(registry, table_name, name)

    if override_select is not None:
        select_list = list(override_select)
    elif query.columns:
        select_list = [ref(c) for c in query.columns]
    else:
        select_list = [sa.literal_column("*")]

    stmt: Any = sa.select(*select_list).select_from(_from_clause(query))
    if query._distinct:
        stmt = stmt.distinct()
    where_pred = _combine_wheres(query.wheres, registry, table_name, dialect)
    if where_pred is not None:
        stmt = stmt.where(where_pred)
    if query._group_by:
        stmt = stmt.group_by(*(ref(g) for g in query._group_by))
    for having in _having_exprs(query):
        stmt = stmt.having(having)

    aliases = select_aliases(query)
    if query.unions:
        if query._for_update:
            raise ValueError("Union queries do not support lock_for_update().")

        # A union is ordered by its output columns, which have no table.
        def output_ref(name: str | RawExpr) -> Any:
            if isinstance(name, RawExpr):
                return ref(name)
            return aliases[name].ref if name in aliases else sa.column(name.split(".")[-1])

        return _order_and_limit(_union_stmt(stmt, query), query, output_ref)

    def order_ref(col: str | RawExpr) -> Any:
        if isinstance(col, str):
            return aliases[col].ref if col in aliases else ref(col)
        # DISTINCT needs what is selected, and PostgreSQL compares parameters by their place.
        same = [found.ref for found in aliases.values() if found.expr == col]
        if not same and query._distinct and col in query.columns:
            before = query.columns[: query.columns.index(col)]
            if not any(_may_hold_several(c) for c in before):
                same = [sa.literal_column(str(len(before) + 1))]
        return same[0] if same else ref(col)

    stmt = _order_and_limit(stmt, query, order_ref)
    if query._for_update and dialect.name != "sqlite":
        stmt = stmt.with_for_update()
    return stmt
