"""Reuse the SELECT statement of a query that differs from an earlier one only in its values.

SQLAlchemy keeps the SQL of a statement, but has to walk through a new statement to find it. That
costs more than sending a simple query. A statement that was used before is found at once.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import sqlalchemy as sa

from karu.db.query_clauses import build_select_stmt
from karu.db.types import coerce_dialect_value, to_db_value

__all__ = ["select_and_values"]

_MAX_KNOWN = 500
_VALUE, _ANY, _PAGING = "karu_p", "karu_any", "param"
_PLACEHOLDERS = frozenset({_VALUE, _ANY, _PAGING})


def _is_pg_array_in(clause: Any, dialect_name: str) -> bool:
    """Return True when a ``where_in`` clause compiles to ``col = ANY(:param)`` on PostgreSQL."""
    if dialect_name != "postgresql" or clause.kind != "in":
        return False
    _, vals, _ = clause.args
    if not isinstance(vals, tuple) or not vals:
        return False
    first = vals[0]
    if first is None or isinstance(first, sa.ClauseElement):
        return False
    first_type = type(first)
    return all(type(v) is first_type for v in vals)


def select_and_values(query: Any) -> tuple[Any, dict[str, Any] | None]:
    """Return the statement for ``query``, and the values to run it with if it holds none."""
    shape = _shape(query)
    if shape is None:
        return build_select_stmt(query), None
    known = query.db.registry.selects
    stmt = known.get(shape)
    if stmt is None:
        if len(known) >= _MAX_KNOWN:
            known.clear()
        stmt = known[shape] = build_select_stmt(_with_placeholders(query))
    return stmt, _values(query)


def _shape(query: Any) -> tuple[Any, ...] | None:
    """Return everything but the values, or None for a query with parts other than these."""
    if query.unions or query.havings:
        return None
    if any(n is not None and type(n) is not int for n in (query._limit, query._offset)):
        return None  # SQLAlchemy converts or refuses it
    if query._offset is not None and query._limit is None:
        return None  # SQLite needs a limit then, and SQLAlchemy adds a value for it
    dialect_name = query.db.dialect.name
    wheres = []
    for clause in query.wheres:
        column = clause.args[0]
        if type(column) is not str:
            return None
        if clause.kind == "cmp":
            _, op, value = clause.args
            if value is None or isinstance(value, sa.ClauseElement):
                return None  # these become a part of the SQL
            wheres.append((clause.boolean, op, column))
        elif clause.kind in ("null", "not_null"):
            wheres.append((clause.boolean, clause.kind, column))
        elif _is_pg_array_in(clause, dialect_name):
            wheres.append((clause.boolean, "in_any", column, clause.args[2]))
        else:
            return None
    if any(name.rpartition(".")[2] in _PLACEHOLDERS for name in query.columns if type(name) is str):
        return None  # SQLAlchemy numbers a second column of that name like the placeholders
    names = (*query.columns, *query._group_by, *(order.col for order in query.orders))
    if any(type(name) is not str for name in names):
        return None
    if any(order.vector_op is not None for order in query.orders):
        return None
    return (
        query.table_name,
        query.columns,
        query._distinct,
        query.joins,
        tuple(wheres),
        query._group_by,
        query.orders,
        query._limit is None,
        query._offset is None,
        query._for_update,
    )


def _values(query: Any) -> dict[str, Any]:
    """Name the values as SQLAlchemy does, so that query listeners see the same SQL."""
    values: dict[str, Any] = {}
    cmp_n = 0
    any_n = 0
    for clause in query.wheres:
        if clause.kind == "cmp":
            cmp_n += 1
            values[f"{_VALUE}_{cmp_n}"] = to_db_value(clause.args[2])
        elif clause.kind == "in":
            any_n += 1
            values[f"{_ANY}_{any_n}"] = [
                coerce_dialect_value(to_db_value(v), "postgresql") for v in clause.args[1]
            ]
    paging = (p for p in (query._limit, query._offset) if p is not None)
    for idx, value in enumerate(paging, 1):
        values[f"{_PAGING}_{idx}"] = value
    return values


def _with_placeholders(query: Any) -> Any:
    """Return ``query`` without its values. Running it without new ones is an error."""

    def placeholder(name: str, type_: Any) -> Any:
        # SQLAlchemy numbers a unique name, and the values it adds on SQLite come after these.
        return sa.bindparam(name, unique=True, type_=type_)

    wheres = tuple(
        replace(clause, args=(*clause.args[:2], placeholder(_VALUE, sa.types.NULLTYPE)))
        if clause.kind == "cmp"
        else replace(
            clause,
            args=(clause.args[0], placeholder(_ANY, sa.types.NULLTYPE), clause.args[2]),
        )
        if clause.kind == "in"
        else clause
        for clause in query.wheres
    )
    limit, offset = (
        None if n is None else placeholder(_PAGING, sa.Integer())
        for n in (query._limit, query._offset)
    )
    return replace(query, wheres=wheres, _limit=limit, _offset=offset)
