"""Give the query builder the dates and decimals that SQLite has no types for.

SQLite keeps dates as text and decimals as numbers, so raw query-builder rows would otherwise carry
strings and floats where Postgres returns ``datetime`` / ``date`` / ``Decimal``. For plain
single-table reads we consult the table's declared column types (``PRAGMA table_info``, cached per
``DB``) and convert those columns. Writes round decimals to the column's scale. Raw SQL
(``db.select`` / ``db.query``), joins and ``RawExpr`` selects are not
converted — only the builder knows which table a key came from.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, time
from typing import Any

import sqlalchemy as sa

from karu.db._decimal import fit, from_number, to_number
from karu.db.errors import DBError

__all__ = ["DecimalKind", "decimal_kind", "fit_decimals", "normalize_sqlite_rows"]

type DecimalKind = tuple[int, int]  # precision and scale

_DATETIME_TYPES = ("DATETIME", "TIMESTAMP")


_DECIMAL = re.compile(r"(?:NUMERIC|DECIMAL)\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)")


def _kind(declared: str) -> str | DecimalKind | None:
    upper = declared.upper()
    if found := _DECIMAL.match(upper):
        return int(found[1]), int(found[2])
    if any(upper.startswith(t) for t in _DATETIME_TYPES):
        return "datetime"
    if upper.startswith("DATE"):
        return "date"
    if upper.startswith("TIME"):
        return "time"
    return None


async def _declared_kinds(conn: Any, db: Any, table: str) -> dict[str, str | DecimalKind]:
    cache: dict[str, dict[str, str | DecimalKind]] = db._declared_kinds
    found = cache.get(table)
    if found is None:
        res = await conn.exec_driver_sql(f'PRAGMA table_info("{table}")')
        found = {}
        for row in res.fetchall():
            kind = _kind(str(row[2] or ""))
            if kind is not None:
                found[str(row[1])] = kind
        cache[table] = found
    return found


async def _forget_outdated_kinds(conn: Any, db: Any) -> None:
    """Forget the declared types if any program has changed the tables since they were read."""
    version = (await conn.exec_driver_sql("PRAGMA schema_version")).scalar()
    if version != db._declared_version:
        db._declared_kinds.clear()
        db._declared_version = version


async def decimal_kind(conn: Any, db: Any, table: str, column: str) -> DecimalKind | None:
    """Return the digits of a decimal column on SQLite, or None for any other column."""
    if db.dialect.name != "sqlite":
        return None
    kind = (await _declared_kinds(conn, db, table)).get(column)
    return kind if isinstance(kind, tuple) else None


async def fit_decimals(
    conn: Any, db: Any, table: str, rows: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Round the values for decimal columns as PostgreSQL does, and refuse those that don't fit."""
    if db.dialect.name != "sqlite":
        return list(rows)
    await _forget_outdated_kinds(conn, db)
    kinds = await _declared_kinds(conn, db, table)
    decimals = {name: kind for name, kind in kinds.items() if isinstance(kind, tuple)}
    return [
        {
            name: _fitted(name, value, decimals[name]) if name in decimals else value
            for name, value in row.items()
        }
        for row in rows
    ]


def _fitted(name: str, value: Any, kind: DecimalKind) -> Any:
    if value is None:
        return None
    if isinstance(value, sa.ClauseElement):
        return sa.func.decimal_round(value, kind[1])
    try:
        return to_number(fit(value, *kind))
    except ValueError as exc:
        raise DBError(f"Column {name!r}: {exc}") from exc


def _parse(value: Any, kind: str | DecimalKind) -> Any:
    try:
        if isinstance(kind, tuple):
            return from_number(value, kind[1])
        if not isinstance(value, str):
            return value
        if kind == "datetime":
            return datetime.fromisoformat(value)
        if kind == "time":
            return time.fromisoformat(value)
        return date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
    except ValueError:
        return value


async def normalize_sqlite_rows(
    conn: Any, query: Any, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Convert dates and decimals in ``rows`` in place (no-op for joins/raw selects)."""
    if not rows or query.joins or query.unions or query_has_non_plain_columns(query):
        return rows
    kinds = await _declared_kinds(conn, query.db, query.table_name)
    if not kinds:
        return rows
    for key in kinds.keys() & rows[0].keys():
        kind = kinds[key]
        for row in rows:
            value = row.get(key)
            if value is not None:
                row[key] = _parse(value, kind)
    return rows


def query_has_non_plain_columns(query: Any) -> bool:
    return any(not isinstance(c, str) for c in query.columns)
