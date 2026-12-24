"""Write statements (INSERT, UPSERT, UPDATE, DELETE) for Query."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Iterable, Sequence
from decimal import Decimal
from typing import Any

import sqlalchemy as sa

from karu.db.engine import exec_stmt
from karu.db.query_clauses import _combine_wheres
from karu.db.types import ExecResult, values

__all__ = ["QueryWriteMixin", "exec_chunk"]


class QueryWriteMixin:
    """Write execution methods mixed into immutable Query."""

    __slots__ = ()

    async def insert(
        self: Any, data: Any, *, returning: Sequence[str] | None = None, idempotent: bool = False
    ) -> ExecResult:
        row = _normalize_row(data)
        tbl = self._table_with((*row, *(returning or ())))
        stmt = _returning(sa.insert(tbl).values(row), tbl, returning)
        return await self.db._run_write(
            lambda c: exec_stmt(c, stmt),
            sql_hint=f"INSERT INTO {self.table_name}",
            params_hint=row,
            idempotent=idempotent,
        )

    async def insert_many(
        self: Any,
        rows: Sequence[Any],
        *,
        returning: Sequence[str] | None = None,
        idempotent: bool = False,
    ) -> ExecResult:
        normalized = _normalize_rows(rows, "insert_many")
        if not normalized:
            return ExecResult(rowcount=0)
        tbl = self._table_with((*normalized[0], *(returning or ())))
        stmt = _returning(sa.insert(tbl), tbl, returning)
        return await self._write_rows("INSERT MANY", stmt, normalized, idempotent)

    async def upsert(
        self: Any,
        rows: Sequence[Any],
        conflict_cols: Sequence[str],
        update_cols: Sequence[str] = (),
        *,
        returning: Sequence[str] | None = None,
        idempotent: bool = False,
    ) -> ExecResult:
        normalized = _normalize_rows(rows, "upsert")
        if not normalized:
            return ExecResult(rowcount=0)
        tbl = self._table_with((*normalized[0], *conflict_cols, *update_cols, *(returning or ())))
        stmt = self.db.dialect.build_upsert(tbl, conflict_cols, update_cols)
        stmt = _returning(stmt, tbl, returning)
        return await self._write_rows("UPSERT", stmt, normalized, idempotent)

    async def update(self: Any, data: Any, *, idempotent: bool = False) -> int:
        _check_writable(self, "update")
        payload = _normalize_row(data)
        if not payload:
            return 0
        stmt = sa.update(self._table_with(payload)).values(payload)
        return await self._write_matching(f"UPDATE {self.table_name}", stmt, payload, idempotent)

    async def increment(
        self: Any, col: str, amount: int | float | Decimal = 1, extra: Any = None
    ) -> int:
        _check_writable(self, "increment")
        payload = {} if extra is None else _normalize_row(extra)
        tbl = self._table_with((col, *payload))
        payload[col] = tbl.c[col] + amount
        hint = f"UPDATE {self.table_name} ({col} += {amount})"
        return await self._write_matching(hint, sa.update(tbl).values(payload), {"delta": amount})

    async def decrement(
        self: Any, col: str, amount: int | float | Decimal = 1, extra: Any = None
    ) -> int:
        _check_writable(self, "decrement")
        return await self.increment(col, -amount, extra)

    async def delete(self: Any, *, idempotent: bool = False) -> int:
        _check_writable(self, "delete")
        stmt = sa.delete(self._table_with(()))
        return await self._write_matching(f"DELETE {self.table_name}", stmt, None, idempotent)

    def _table_with(self: Any, cols: Iterable[str]) -> sa.Table:
        """Return the table as subqueries see it, so that they correlate with the written rows."""
        for name in cols:
            self.db.registry.column(self.table_name, name)
        return self.db.registry.table(self.table_name)

    async def _write_rows(
        self: Any, verb: str, stmt: Any, rows: list[dict[str, Any]], idempotent: bool
    ) -> ExecResult:
        bound: list[dict[str, Any]] | None = rows
        if any(isinstance(val, sa.ClauseElement) for row in rows for val in row.values()):
            stmt, bound = stmt.values(rows), None  # SQL expressions can't be parameters

        async def _run(conn: Any) -> ExecResult:
            if rows[0]:
                return await exec_stmt(conn, stmt, bound)
            # Without columns, a list of rows would set every known column to NULL.
            results = [await exec_stmt(conn, stmt.values({})) for _ in rows]
            returned = tuple(row for res in results for row in res.rows)
            return ExecResult(sum(r.rowcount for r in results), results[-1].lastrowid, returned)

        return await self.db._run_write(
            _run,
            sql_hint=f"{verb} INTO {self.table_name}",
            params_hint=f"{len(rows)} rows",
            idempotent=idempotent,
            undo_on_error=len(rows) > 1,
        )

    async def _write_matching(
        self: Any, sql_hint: str, stmt: Any, params_hint: Any, idempotent: bool = False
    ) -> int:
        db = self.db
        predicate = _combine_wheres(self.wheres, db.registry, self.table_name, db.dialect)
        if predicate is not None:
            stmt = stmt.where(predicate)
        res: ExecResult = await db._run_write(
            lambda c: exec_stmt(c, stmt),
            sql_hint=sql_hint,
            params_hint=params_hint,
            idempotent=idempotent,
        )
        return res.rowcount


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


def _normalize_row(data: Any) -> dict[str, Any]:
    out = values(data)
    for col, val in out.items():
        if isinstance(val, dict):
            raise TypeError(
                f"Column {col!r} was given a dict; the query builder does not JSON-encode. "
                f"Wrap it as karu.db.JSON({{...}}) or write via a model with a json_col() field."
            )
    return out


def _normalize_rows(rows: Sequence[Any], op: str) -> list[dict[str, Any]]:
    out = [_normalize_row(row) for row in rows]
    for idx, row in enumerate(out):
        if row.keys() != out[0].keys():
            missing = sorted(out[0].keys() - row.keys())
            extra = sorted(row.keys() - out[0].keys())
            raise ValueError(
                f"All rows in {op}() must have the same set of columns "
                f"(row {idx} missing={missing}, extra={extra})."
            )
    return out


def _returning(stmt: Any, tbl: sa.Table, cols: Sequence[str] | None) -> Any:
    return stmt.returning(*(tbl.c[c] for c in cols)) if cols else stmt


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
