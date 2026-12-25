"""Reuse the SELECT statement of a query that differs from an earlier one only in its values.

SQLAlchemy keeps the SQL of a statement, but has to walk through a new statement to find it. That
costs more than sending a simple query. A statement that was used before is found at once.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import sqlalchemy as sa

from karu.db.query_clauses import build_select_stmt
from karu.db.types import to_db_value

__all__ = ["select_and_values"]

_MAX_KNOWN = 500
_VALUE, _PAGING = "karu_p", "param"  # the names of ``bind_value()`` and of SQLAlchemy's limits
_PLACEHOLDERS = frozenset({_VALUE, _PAGING})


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
    compared = (clause.args[2] for clause in query.wheres if clause.kind == "cmp")
    values = {f"{_VALUE}_{n}": to_db_value(value) for n, value in enumerate(compared, 1)}
    paging = (n for n in (query._limit, query._offset) if n is not None)
    return values | {f"{_PAGING}_{n}": value for n, value in enumerate(paging, 1)}


def _with_placeholders(query: Any) -> Any:
    """Return ``query`` without its values. Running it without new ones is an error."""

    def placeholder(name: str, type_: Any) -> Any:
        # SQLAlchemy numbers a unique name, and the values it adds on SQLite come after these.
        return sa.bindparam(name, unique=True, type_=type_)

    wheres = tuple(
        replace(clause, args=(*clause.args[:2], placeholder(_VALUE, sa.types.NULLTYPE)))
        if clause.kind == "cmp"
        else clause
        for clause in query.wheres
    )
    limit, offset = (
        None if n is None else placeholder(_PAGING, sa.Integer())
        for n in (query._limit, query._offset)
    )
    return replace(query, wheres=wheres, _limit=limit, _offset=offset)
