"""Write statement execution helpers (INSERT, UPSERT, UPDATE, DELETE) for Query."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import sqlalchemy as sa

from karu.db.dialect import validate_identifier
from karu.db.query_clauses import WhereClause, _combine_wheres
from karu.db.types import ExecResult, values

__all__ = [
    "QueryWriteMixin",
    "exec_chunk",
    "exec_delete",
    "exec_inc_dec",
    "exec_insert",
    "exec_insert_many",
    "exec_update",
    "exec_upsert",
]


class QueryWriteMixin:
    """Write execution methods mixed into immutable Query."""

    __slots__ = ()

    async def insert(
        self: Any, data: Any, *, returning: Sequence[str] | None = None, idempotent: bool = False
    ) -> ExecResult:
        return await exec_insert(
            self.db, self.table_name, data, returning=returning, idempotent=idempotent
        )

    async def insert_many(
        self: Any,
        rows: Sequence[Any],
        *,
        returning: Sequence[str] | None = None,
        idempotent: bool = False,
    ) -> ExecResult:
        return await exec_insert_many(
            self.db, self.table_name, rows, returning=returning, idempotent=idempotent
        )

    async def upsert(
        self: Any,
        rows: Sequence[Any],
        conflict_cols: Sequence[str],
        update_cols: Sequence[str] = (),
        *,
        returning: Sequence[str] | None = None,
        idempotent: bool = False,
    ) -> ExecResult:
        return await exec_upsert(
            self.db,
            self.table_name,
            rows,
            conflict_cols,
            update_cols,
            returning=returning,
            idempotent=idempotent,
        )

    async def update(self: Any, data: Any, *, idempotent: bool = False) -> int:
        return await exec_update(self.db, self.table_name, self.wheres, data, idempotent=idempotent)

    async def increment(self: Any, col: str, amount: int | float = 1, extra: Any = None) -> int:
        return await exec_inc_dec(self.db, self.table_name, self.wheres, col, amount, extra)

    async def decrement(self: Any, col: str, amount: int | float = 1, extra: Any = None) -> int:
        return await exec_inc_dec(self.db, self.table_name, self.wheres, col, -amount, extra)

    async def delete(self: Any, *, idempotent: bool = False) -> int:
        return await exec_delete(self.db, self.table_name, self.wheres, idempotent=idempotent)


def _normalize_row(data: Any) -> dict[str, Any]:
    extracted = values(data)
    for col in extracted:
        validate_identifier(col)
    return extracted


def _table_with_cols(table_name: str, col_names: Sequence[str]) -> Any:
    validate_identifier(table_name)
    unique_cols = list(dict.fromkeys(col_names))
    for c in unique_cols:
        validate_identifier(c)
    return sa.table(table_name, *(sa.column(c) for c in unique_cols))


async def _exec_and_collect(conn: Any, stmt: Any) -> ExecResult:
    res = await conn.execute(stmt)
    rows: tuple[dict[str, Any], ...] = ()
    if res.returns_rows:
        rows = tuple(dict(r) for r in res.mappings().all())
    lastrowid = getattr(res, "lastrowid", None)
    return ExecResult(rowcount=int(res.rowcount or 0), lastrowid=lastrowid, rows=rows)


async def exec_insert(
    db: Any,
    table_name: str,
    data: Any,
    *,
    returning: Sequence[str] | None = None,
    idempotent: bool = False,
) -> ExecResult:
    row = _normalize_row(data)
    ret = tuple(validate_identifier(c) for c in returning) if returning else ()
    tbl = _table_with_cols(table_name, (*row.keys(), *ret))
    stmt: Any = sa.insert(tbl).values(row)
    if ret:
        stmt = stmt.returning(*(tbl.c[c] for c in ret))
    return await db._run_write(
        lambda c: _exec_and_collect(c, stmt),
        sql_hint=f"INSERT INTO {table_name}",
        params_hint=row,
        idempotent=idempotent,
    )


async def exec_insert_many(
    db: Any,
    table_name: str,
    rows: Sequence[Any],
    *,
    returning: Sequence[str] | None = None,
    idempotent: bool = False,
) -> ExecResult:
    normalized = [_normalize_row(r) for r in rows]
    if not normalized:
        return ExecResult(rowcount=0)
    all_cols = [c for r in normalized for c in r]
    ret = tuple(validate_identifier(c) for c in returning) if returning else ()
    tbl = _table_with_cols(table_name, (*all_cols, *ret))
    stmt: Any = sa.insert(tbl).values(normalized)
    if ret:
        stmt = stmt.returning(*(tbl.c[c] for c in ret))
    return await db._run_write(
        lambda c: _exec_and_collect(c, stmt),
        sql_hint=f"INSERT MANY INTO {table_name}",
        params_hint=f"{len(normalized)} rows",
        idempotent=idempotent,
    )


async def exec_upsert(
    db: Any,
    table_name: str,
    rows: Sequence[Any],
    conflict_cols: Sequence[str],
    update_cols: Sequence[str] = (),
    *,
    returning: Sequence[str] | None = None,
    idempotent: bool = False,
) -> ExecResult:
    normalized = [_normalize_row(r) for r in rows]
    if not normalized:
        return ExecResult(rowcount=0)
    c_cols = tuple(validate_identifier(c) for c in conflict_cols)
    u_cols = tuple(validate_identifier(c) for c in update_cols)
    ret = tuple(validate_identifier(c) for c in returning) if returning else ()
    all_cols = [c for r in normalized for c in r]
    tbl = _table_with_cols(table_name, (*all_cols, *c_cols, *u_cols, *ret))
    stmt = db.dialect.build_upsert(tbl, normalized, c_cols, u_cols, ret)
    return await db._run_write(
        lambda c: _exec_and_collect(c, stmt),
        sql_hint=f"UPSERT INTO {table_name}",
        params_hint=f"{len(normalized)} rows",
        idempotent=idempotent,
    )


async def exec_update(
    db: Any,
    table_name: str,
    wheres: tuple[WhereClause, ...],
    data: Any,
    *,
    idempotent: bool = False,
) -> int:
    payload = _normalize_row(data)
    if not payload:
        return 0
    tbl = _table_with_cols(table_name, list(payload.keys()))
    stmt: Any = sa.update(tbl).values(payload)
    where_pred = _combine_wheres(wheres, None, table_name, db.dialect)
    if where_pred is not None:
        stmt = stmt.where(where_pred)
    res: ExecResult = await db._run_write(
        lambda c: _exec_and_collect(c, stmt),
        sql_hint=f"UPDATE {table_name}",
        params_hint=payload,
        idempotent=idempotent,
    )
    return res.rowcount


async def exec_inc_dec(
    db: Any,
    table_name: str,
    wheres: tuple[WhereClause, ...],
    col: str,
    delta: int | float,
    extra: Any = None,
) -> int:
    validate_identifier(col)
    payload: dict[str, Any] = _normalize_row(extra) if extra is not None else {}
    tbl = _table_with_cols(table_name, [col, *payload.keys()])
    payload[col] = tbl.c[col] + delta
    stmt: Any = sa.update(tbl).values(payload)
    where_pred = _combine_wheres(wheres, None, table_name, db.dialect)
    if where_pred is not None:
        stmt = stmt.where(where_pred)
    res: ExecResult = await db._run_write(
        lambda c: _exec_and_collect(c, stmt),
        sql_hint=f"UPDATE {table_name} ({col} += {delta})",
        params_hint={"delta": delta},
        idempotent=False,
    )
    return res.rowcount


async def exec_delete(
    db: Any,
    table_name: str,
    wheres: tuple[WhereClause, ...],
    *,
    idempotent: bool = False,
) -> int:
    tbl = _table_with_cols(table_name, ())
    stmt: Any = sa.delete(tbl)
    where_pred = _combine_wheres(wheres, None, table_name, db.dialect)
    if where_pred is not None:
        stmt = stmt.where(where_pred)
    res: ExecResult = await db._run_write(
        lambda c: _exec_and_collect(c, stmt),
        sql_hint=f"DELETE {table_name}",
        params_hint=None,
        idempotent=idempotent,
    )
    return res.rowcount


async def exec_chunk(
    query: Any, size: int, fn: Callable[[list[dict[str, Any]]], Awaitable[Any] | Any]
) -> None:
    if size <= 0:
        raise ValueError("chunk size must be positive.")
    offset = query._offset or 0
    while True:
        batch = await query.limit(size).offset(offset).get()
        if not batch:
            break
        res = fn(batch)
        if inspect.isawaitable(res):
            await res
        if len(batch) < size:
            break
        offset += size
