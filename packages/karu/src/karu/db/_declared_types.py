"""Normalise SQLite temporal text to ``datetime`` / ``date`` using declared column types.

SQLite has no native temporal storage class, so raw query-builder rows would otherwise carry ISO
strings where Postgres returns ``datetime`` / ``date``. For plain single-table reads we consult the
table's declared column types (``PRAGMA table_info``, cached per ``DB``) and parse columns declared
as ``DATETIME`` / ``TIMESTAMP`` / ``DATE``. Raw SQL (``db.select`` / ``db.query``), joins and
``RawExpr`` selects are not converted — only the builder knows which table a key came from.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

__all__ = ["normalize_sqlite_rows"]

_DATETIME_TYPES = ("DATETIME", "TIMESTAMP")


def _kind(declared: str) -> str | None:
    upper = declared.upper()
    if any(upper.startswith(t) for t in _DATETIME_TYPES):
        return "datetime"
    if upper.startswith("DATE"):
        return "date"
    if upper.startswith("TIME"):
        return "time"
    return None


async def _declared_kinds(conn: Any, db: Any, table: str) -> dict[str, str]:
    cache: dict[str, dict[str, str]] = db._declared_kinds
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


def _parse(value: str, kind: str) -> Any:
    try:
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
    """Convert temporal text columns of ``rows`` in place (no-op for joins/raw selects)."""
    if not rows or query.joins or query.unions or query_has_non_plain_columns(query):
        return rows
    kinds = await _declared_kinds(conn, query.db, query.table_name)
    if not kinds:
        return rows
    for key in kinds.keys() & rows[0].keys():
        kind = kinds[key]
        for row in rows:
            value = row.get(key)
            if isinstance(value, str):
                row[key] = _parse(value, kind)
    return rows


def query_has_non_plain_columns(query: Any) -> bool:
    return any(not isinstance(c, str) for c in query.columns)
