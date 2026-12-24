"""Immutable query clauses, operator validation, and SQLAlchemy Core SELECT compilation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.sql.elements import ColumnElement

from karu.db._search_clauses import compile_full_text_clause, compile_vector_order
from karu.db._where_in import compile_in
from karu.db.dialect import Dialect, validate_identifier
from karu.db.errors import InvalidIdentifierError
from karu.db.registry import TableRegistry
from karu.db.types import RawExpr

__all__ = [
    "ALLOWED_OPS",
    "JoinClause",
    "OrderClause",
    "WhereClause",
    "bind_value",
    "build_select_stmt",
    "coerce_dialect_value",
    "col_ref",
    "validate_operator",
]


def coerce_dialect_value(val: Any, dialect_name: str) -> Any:
    """Coerce datetime/date/Decimal values for untyped SQLite binds (Python 3.13 -Werror safe)."""
    if dialect_name != "sqlite":
        return val
    if isinstance(val, (datetime, date, time)):
        return val.isoformat()
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise ValueError(f"Cannot bind non-finite Decimal {val!r} to SQLite.")
        return format(val, "f")
    if isinstance(val, UUID):
        return str(val)
    return val


def bind_value(val: Any, dialect_name: str) -> Any:
    """Prepare a value to compare with a column.

    PostgreSQL gives a string without a type the column's own, such as ``bigint``, ``uuid`` or an
    enum, and refuses to compare those with a ``varchar``.
    """
    val = coerce_dialect_value(val, dialect_name)
    if dialect_name == "postgresql" and isinstance(val, str):
        return sa.literal(val, sa.types.NullType())
    if isinstance(val, bool):  # which SQLAlchemy would only compare with = and !=
        return sa.literal(val, sa.Boolean())
    return val


ALLOWED_OPS: frozenset[str] = frozenset({"=", "!=", "<>", "<", "<=", ">", ">=", "like", "ilike"})


def validate_operator(op: str) -> str:
    """Validate a SQL comparison operator against the explicit allowlist."""
    normalized = op.strip().lower()
    if normalized not in ALLOWED_OPS:
        raise InvalidIdentifierError(f"Unsupported SQL comparison operator: {op!r}")
    return normalized


def col_ref(
    registry: TableRegistry | None,
    table_name: str,
    name: str | RawExpr,
) -> Any:
    """Resolve a column name, 'table.*', '*', or RawExpr to a SQLAlchemy element."""
    if isinstance(name, RawExpr):
        return sa.text(name.sql).bindparams(**name.params)
    if name == "*":
        return sa.literal_column("*")
    if name.endswith(".*"):
        tbl = name[:-2]
        validate_identifier(tbl)
        return sa.literal_column(f"{tbl}.*")
    if registry is None:
        validate_identifier(name)
        bare = name.split(".")[-1]
        return sa.column(bare)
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


def _apply_binary_op(left: ColumnElement[Any], op: str, val: Any) -> ColumnElement[bool]:
    if op == "=":
        return left.is_(None) if val is None else (left == val)
    if op in ("!=", "<>"):
        return left.is_not(None) if val is None else (left != val)
    if op == "<":
        return left < val
    if op == "<=":
        return left <= val
    if op == ">":
        return left > val
    if op == ">=":
        return left >= val
    if op == "like":
        return left.like(val, escape="\\")
    if op == "ilike":
        return left.ilike(val, escape="\\")
    raise InvalidIdentifierError(f"Unsupported SQL comparison operator: {op!r}")


def _compile_where_clause(
    clause: WhereClause,
    registry: TableRegistry | None,
    table_name: str,
    dialect: Dialect,
) -> Any:
    kind = clause.kind
    args = clause.args
    if kind == "cmp":
        col, op, val = args
        coerced = bind_value(val, dialect.name)
        return _apply_binary_op(col_ref(registry, table_name, col), op, coerced)
    if kind == "in":
        col, vals, negate = args
        ref = col_ref(registry, table_name, col)
        return compile_in(ref, vals, negate, dialect, coerce_dialect_value)
    if kind == "null":
        (col,) = args
        return col_ref(registry, table_name, col).is_(None)
    if kind == "not_null":
        (col,) = args
        return col_ref(registry, table_name, col).is_not(None)
    if kind == "between":
        col, low, high = args
        return col_ref(registry, table_name, col).between(
            bind_value(low, dialect.name),
            bind_value(high, dialect.name),
        )
    if kind == "contains":
        col, needle = args
        return col_ref(registry, table_name, col).icontains(needle, autoescape=True)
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
        )
    if kind == "expr":
        (build,) = args
        return build(lambda name: col_ref(registry, table_name, name), dialect)
    if kind == "raw":
        (expr,) = args
        return sa.text(expr.sql).bindparams(**expr.params)
    raise ValueError(f"Unknown where clause kind: {kind!r}")


def _combine_wheres(
    wheres: tuple[WhereClause, ...],
    registry: TableRegistry | None,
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


def build_select_stmt(
    *,
    registry: TableRegistry,
    dialect: Dialect,
    table_name: str,
    columns: tuple[str | RawExpr, ...],
    distinct: bool,
    joins: tuple[JoinClause, ...],
    wheres: tuple[WhereClause, ...],
    group_by: tuple[str, ...],
    havings: tuple[tuple[str, str, Any], ...],
    orders: tuple[OrderClause, ...],
    limit: int | None,
    offset: int | None,
    for_update: bool,
    unions: tuple[tuple[Any, bool], ...],
    override_select: tuple[Any, ...] | None = None,
) -> Any:
    """Compile immutable query state into a SQLAlchemy Core Select or CompoundSelect."""
    base_tbl = registry.table(table_name)
    if override_select is not None:
        select_list = list(override_select)
    elif columns:
        select_list = [col_ref(registry, table_name, c) for c in columns]
    else:
        select_list = [sa.literal_column("*")]

    stmt: Any = sa.select(*select_list)
    if joins:
        from_clause: Any = base_tbl
        for j in joins:
            right_tbl = registry.table(j.table)
            on_expr = _apply_binary_op(
                registry.column(table_name, j.left),
                j.op,
                registry.column(j.table, j.right),
            )
            if j.join_type == "left":
                from_clause = from_clause.join(right_tbl, on_expr, isouter=True)
            elif j.join_type == "right":
                from_clause = right_tbl.join(from_clause, on_expr, isouter=True)
            else:
                from_clause = from_clause.join(right_tbl, on_expr, isouter=False)
        stmt = stmt.select_from(from_clause)
    else:
        stmt = stmt.select_from(base_tbl)

    if distinct:
        stmt = stmt.distinct()

    where_pred = _combine_wheres(wheres, registry, table_name, dialect)
    if where_pred is not None:
        stmt = stmt.where(where_pred)

    if group_by:
        stmt = stmt.group_by(*(col_ref(registry, table_name, g) for g in group_by))

    for col, op, val in havings:
        stmt = stmt.having(_apply_binary_op(col_ref(registry, table_name, col), op, val))

    if orders:
        order_exprs = []
        for o in orders:
            if o.vector_op is not None and o.vector_literal is not None:
                order_exprs.append(
                    compile_vector_order(
                        registry=registry,
                        table_name=table_name,
                        dialect=dialect,
                        col=str(o.col),
                        vector_op=o.vector_op,
                        vector_literal=o.vector_literal,
                        col_ref_fn=col_ref,
                    )
                )
            else:
                c = col_ref(registry, table_name, o.col)
                order_exprs.append(sa.desc(c) if o.direction == "desc" else sa.asc(c))
        stmt = stmt.order_by(*order_exprs)

    if limit is not None:
        stmt = stmt.limit(limit)
    if offset is not None:
        stmt = stmt.offset(offset)
    if for_update and dialect.name != "sqlite":
        stmt = stmt.with_for_update()

    if unions:
        parts = [stmt]
        for other, union_all in unions:
            other_stmt = other.to_select()
            stmt = sa.union_all(stmt, other_stmt) if union_all else sa.union(stmt, other_stmt)
            parts.append(other_stmt)
    return stmt
