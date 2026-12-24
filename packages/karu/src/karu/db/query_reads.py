"""Read execution and raw-expression safety helpers for Query."""

from __future__ import annotations

from typing import Any

from karu.db._declared_types import normalize_sqlite_rows
from karu.db.types import RawExpr

__all__ = ["exec_aggregate", "exec_exists", "exec_get", "query_has_raw_expr"]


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


async def exec_get(query: Any) -> list[dict[str, Any]]:
    stmt = query.to_select()

    async def _run(conn: Any) -> list[dict[str, Any]]:
        res = await conn.execute(stmt)
        rows = [dict(r) for r in res.mappings().all()]
        if query.db.dialect.name == "sqlite":
            rows = await normalize_sqlite_rows(conn, query, rows)
        return rows

    return await query.db._run_read(
        _run,
        sql_hint=str(stmt),
        force_writer=query._force_writer,
        retry_safe=not query_has_raw_expr(query),
    )


async def exec_exists(query: Any, stmt: Any) -> bool:
    async def _run(conn: Any) -> Any:
        return (await conn.execute(stmt)).first()

    return (
        await query.db._run_read(
            _run,
            sql_hint=str(stmt),
            force_writer=query._force_writer,
            retry_safe=not query_has_raw_expr(query),
        )
    ) is not None


async def exec_aggregate(query: Any, stmt: Any) -> Any:
    async def _run(conn: Any) -> Any:
        return (await conn.execute(stmt)).scalar_one_or_none()

    return await query.db._run_read(
        _run,
        sql_hint=str(stmt),
        force_writer=query._force_writer,
        retry_safe=not query_has_raw_expr(query),
    )
