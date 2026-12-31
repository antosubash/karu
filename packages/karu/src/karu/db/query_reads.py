"""Read execution and raw-expression safety helpers for Query."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.exc import OperationalError

from karu.db._decimal import from_number
from karu.db._declared_types import decimal_kind, normalize_sqlite_rows
from karu.db._known_selects import select_and_values
from karu.db.engine import fetch_all, fetch_scalar
from karu.db.errors import DBError
from karu.db.types import RawExpr

__all__ = [
    "exec_aggregate",
    "exec_column_aggregate",
    "exec_get",
    "exec_row",
    "query_has_raw_expr",
]


def query_has_raw_expr(query: Any) -> bool:
    """Return True if query or any nested subquery/union contains a RawExpr."""
    if any(isinstance(c, RawExpr) for c in query.columns):
        return True
    if any(isinstance(o.col, RawExpr) for o in query.orders):
        return True
    if any(isinstance(h.col, RawExpr) for h in query.havings):
        return True
    for w in query.wheres:
        if w.kind == "raw" or isinstance(w.args[0], RawExpr):
            return True
        nested = w.args[0] if w.kind == "exists" else w.args[1] if w.kind == "in" else None
        if hasattr(nested, "to_select") and query_has_raw_expr(nested):
            return True
    return any(query_has_raw_expr(other) for other, _ in query.unions)


async def _read(
    query: Any,
    stmt: Any,
    fn: Callable[[Any], Awaitable[Any]],
    *,
    retry_safe: bool | None = None,
) -> Any:
    return await query.db._run_read(
        fn,
        sql_hint=stmt,
        force_writer=query._force_writer,
        retry_safe=(not query_has_raw_expr(query)) if retry_safe is None else retry_safe,
    )


async def exec_get(query: Any) -> list[dict[str, Any]]:
    stmt, values = select_and_values(query)

    async def _run(conn: Any) -> list[dict[str, Any]]:
        rows = await fetch_all(conn, stmt, values)
        if query.db.dialect.name == "sqlite":
            rows = await normalize_sqlite_rows(conn, query, rows)
        return rows

    return await _read(query, stmt, _run, retry_safe=True if values is not None else None)


async def exec_aggregate(query: Any, stmt: Any) -> Any:
    return await _read(query, stmt, lambda conn: fetch_scalar(conn, stmt))


async def exec_column_aggregate(query: Any, col: str, build: Callable[[bool], Any]) -> Any:
    """Run ``build(is_decimal)``. On SQLite, a decimal column needs exact arithmetic."""
    table, _, name = col.rpartition(".")

    async def _run(conn: Any) -> Any:
        kind = None
        if table in ("", query.table_name) and not query.unions and name not in raw_names:
            kind = await decimal_kind(conn, query.db, query.table_name, name)
        if kind is None:
            return await fetch_scalar(conn, build(False))
        try:
            value = await fetch_scalar(conn, build(True))
            return None if value is None else from_number(value, kind[1])
        except (OperationalError, ValueError) as exc:
            if isinstance(exc, OperationalError) and "user-defined" not in str(exc.orig):
                raise
            raise DBError(
                f"SQLite can't calculate with {query.table_name}.{name}: a value is not a number, "
                "which migrate:check would report, or the result has more than 15 digits."
            ) from exc

    raw_names = {c.sql.split()[-1].strip('"') for c in query.columns if isinstance(c, RawExpr)}
    return await _read(query, build(False), _run)


async def exec_row(query: Any, stmt: Any) -> Any:
    async def _run(conn: Any) -> Any:
        return (await conn.execute(stmt)).first()

    return await _read(query, stmt, _run)
