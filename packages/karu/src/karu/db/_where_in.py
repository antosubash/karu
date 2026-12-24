"""``where_in`` value normalization and compilation (value lists or one-column subqueries)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.sql.elements import ColumnElement

from karu.db.types import coerce_dialect_value, to_db_value

__all__ = ["compile_in", "in_values"]


def in_values(vals: Any) -> Any:
    """Return a tuple of values, or a one-column Query when given a Query / ModelQuery."""
    effective = getattr(vals, "_effective_query", None)
    if callable(effective):  # ModelQuery: select its primary key unless columns were chosen
        query = effective()
        return query if query.columns else query.select(vals.spec.pk_column)
    if callable(getattr(vals, "to_select", None)):
        if len(vals.columns) != 1 or vals.columns[0] == "*":
            raise ValueError("where_in() subqueries must select exactly one column.")
        return vals
    return tuple(vals)


def compile_in(
    col_expr: ColumnElement[Any], vals: Any, negate: bool, dialect: Any
) -> ColumnElement[bool]:
    """Compile ``col IN (...)`` for a value tuple or ``col IN (SELECT ...)`` for a subquery."""
    if callable(getattr(vals, "to_select", None)):
        sub = vals.to_select()
        return col_expr.not_in(sub) if negate else col_expr.in_(sub)
    coerced = [coerce_dialect_value(to_db_value(v), dialect.name) for v in vals]
    return dialect.build_in_predicate(col_expr, coerced, negate=negate)
