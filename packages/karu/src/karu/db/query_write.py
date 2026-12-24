"""Write statement execution helpers (INSERT, UPSERT, UPDATE, DELETE) for Query."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal
from typing import Any

import sqlalchemy as sa

from karu.db.dialect import validate_identifier
from karu.db.engine import exec_stmt
from karu.db.query_clauses import WhereClause, _combine_wheres, coerce_dialect_value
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
        _check_writable(self, "update")
        return await exec_update(self.db, self.table_name, self.wheres, data, idempotent=idempotent)

    async def increment(
        self: Any, col: str, amount: int | float | Decimal = 1, extra: Any = None
    ) -> int:
        _check_writable(self, "increment")
        return await exec_inc_dec(self.db, self.table_name, self.wheres, col, amount, extra)

    async def decrement(
        self: Any, col: str, amount: int | float | Decimal = 1, extra: Any = None
    ) -> int:
        _check_writable(self, "decrement")
        return await exec_inc_dec(self.db, self.table_name, self.wheres, col, -amount, extra)

    async def delete(self: Any, *, idempotent: bool = False) -> int:
        _check_writable(self, "delete")
        return await exec_delete(self.db, self.table_name, self.wheres, idempotent=idempotent)


def _check_writable(query: Any, op: str) -> None:
    """Refuse query state that an UPDATE or DELETE would ignore, as it would hit other rows."""
    if query.joins or query.unions:
        raise ValueError(
            f"Joined or union queries do not support {op}(); use a where_exists() subquery instead."
        )
    ignored = {
        "limit()": query._limit is not None,
        "offset()": query._offset is not None,
        "group_by()": bool(query._group_by),
        "having()": bool(query.havings),
        "distinct()": query._distinct,
    }
    names = ", ".join(name for name, used in ignored.items() if used)
    if names:
        raise ValueError(
            f"{op}() ignores {names}; select the rows with where_in() and a subquery instead."
        )
    for clause in query.wheres:
        cols = clause.args[0] if clause.kind == "full_text" else clause.args[:1]
        for col in cols:
            table, dot, _ = col.partition(".") if isinstance(col, str) else ("", "", "")
            if dot and table != query.table_name:
                raise ValueError(
                    f"{op}() on {query.table_name!r} can't filter on {col!r}; "
                    "use a where_exists() subquery instead."
                )


def _validate_uniform_rows(rows: list[dict[str, Any]], op: str) -> list[str]:
    first_cols = list(rows[0].keys())
    expected = set(first_cols)
    for idx, row in enumerate(rows[1:], start=1):
        row_keys = set(row.keys())
        if row_keys != expected:
            missing = sorted(expected - row_keys)
            extra = sorted(row_keys - expected)
            raise ValueError(
                f"All rows in {op}() must have the same set of columns "
                f"(row {idx} missing={missing}, extra={extra})."
            )
    return first_cols


def _normalize_row(data: Any, dialect_name: str = "sqlite") -> dict[str, Any]:
    extracted = values(data)
    out: dict[str, Any] = {}
    for col, val in extracted.items():
        validate_identifier(col)
        if isinstance(val, dict):
            raise TypeError(
                f"Column {col!r} was given a dict; the query builder does not JSON-encode. "
                f"Wrap it as karu.db.JSON({{...}}) or write via a model with a json_col() field."
            )
        out[col] = coerce_dialect_value(val, dialect_name)
    return out


def _table_with_cols(db: Any, table_name: str, col_names: Sequence[str]) -> sa.Table:
    """Return the table as subqueries see it, so that they correlate with the written rows."""
    for name in col_names:
        db.registry.column(table_name, name)
    return db.registry.table(table_name)


def _matching(stmt: Any, db: Any, table_name: str, wheres: tuple[WhereClause, ...]) -> Any:
    predicate = _combine_wheres(wheres, db.registry, table_name, db.dialect)
    return stmt if predicate is None else stmt.where(predicate)


def _with_rows(stmt: Any, rows: list[dict[str, Any]]) -> tuple[Any, list[dict[str, Any]] | None]:
    """Pass rows as parameters, unless one holds a SQL expression that must be compiled."""
    if any(isinstance(val, sa.ClauseElement) for row in rows for val in row.values()):
        return stmt.values(rows), None
    return stmt, rows


async def exec_insert(
    db: Any,
    table_name: str,
    data: Any,
    *,
    returning: Sequence[str] | None = None,
    idempotent: bool = False,
) -> ExecResult:
    row = _normalize_row(data, db.dialect.name)
    ret = tuple(validate_identifier(c) for c in returning) if returning else ()
    tbl = _table_with_cols(db, table_name, (*row.keys(), *ret))
    stmt: Any = sa.insert(tbl).values(row)
    if ret:
        stmt = stmt.returning(*(tbl.c[c] for c in ret))
    return await db._run_write(
        lambda c: exec_stmt(c, stmt),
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
    normalized = [_normalize_row(r, db.dialect.name) for r in rows]
    if not normalized:
        return ExecResult(rowcount=0)
    all_cols = _validate_uniform_rows(normalized, "insert_many")
    ret = tuple(validate_identifier(c) for c in returning) if returning else ()
    tbl = _table_with_cols(db, table_name, (*all_cols, *ret))
    stmt: Any = sa.insert(tbl)
    if ret:
        stmt = stmt.returning(*(tbl.c[c] for c in ret))
    return await db._run_write(
        lambda c: exec_stmt(c, *_with_rows(stmt, normalized)),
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
    normalized = [_normalize_row(r, db.dialect.name) for r in rows]
    if not normalized:
        return ExecResult(rowcount=0)
    all_cols = _validate_uniform_rows(normalized, "upsert")
    c_cols = tuple(validate_identifier(c) for c in conflict_cols)
    u_cols = tuple(validate_identifier(c) for c in update_cols)
    ret = tuple(validate_identifier(c) for c in returning) if returning else ()
    tbl = _table_with_cols(db, table_name, (*all_cols, *c_cols, *u_cols, *ret))
    stmt = db.dialect.build_upsert(tbl, c_cols, u_cols, ret)
    return await db._run_write(
        lambda c: exec_stmt(c, *_with_rows(stmt, normalized)),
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
    payload = _normalize_row(data, db.dialect.name)
    if not payload:
        return 0
    tbl = _table_with_cols(db, table_name, list(payload.keys()))
    stmt: Any = sa.update(tbl).values(payload)
    stmt = _matching(stmt, db, table_name, wheres)
    res: ExecResult = await db._run_write(
        lambda c: exec_stmt(c, stmt),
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
    delta: int | float | Decimal,
    extra: Any = None,
) -> int:
    validate_identifier(col)
    payload: dict[str, Any] = _normalize_row(extra, db.dialect.name) if extra is not None else {}
    tbl = _table_with_cols(db, table_name, [col, *payload.keys()])
    payload[col] = tbl.c[col] + delta
    stmt: Any = sa.update(tbl).values(payload)
    stmt = _matching(stmt, db, table_name, wheres)
    res: ExecResult = await db._run_write(
        lambda c: exec_stmt(c, stmt),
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
    tbl = _table_with_cols(db, table_name, ())
    stmt: Any = sa.delete(tbl)
    stmt = _matching(stmt, db, table_name, wheres)
    res: ExecResult = await db._run_write(
        lambda c: exec_stmt(c, stmt),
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
    offset, remaining = query._offset or 0, query._limit
    while remaining is None or remaining > 0:
        take = size if remaining is None else min(size, remaining)
        batch = await query.limit(take).offset(offset).get()
        if not batch:
            break
        res = fn(batch)
        if inspect.isawaitable(res):
            await res
        if len(batch) < take:
            break
        offset += take
        if remaining is not None:
            remaining -= take
