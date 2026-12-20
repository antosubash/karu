"""Execution helpers that give write statements a meaningful ``ExecResult.rowcount``."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from karu.db.types import ExecResult

__all__ = ["exec_and_collect", "measure_returning"]


async def exec_and_collect(conn: Any, stmt: Any, *, hide_rows: bool = False) -> ExecResult:
    """Run ``stmt``; when the driver reports ``rowcount == -1`` fall back to RETURNING row count.

    ``hide_rows`` drops rows that were only added to measure the affected count.
    """
    res = await conn.execute(stmt)
    rows: tuple[dict[str, Any], ...] = ()
    if res.returns_rows:
        rows = tuple(dict(r) for r in res.mappings().all())
    count = int(res.rowcount or 0)
    if count < 0 and res.returns_rows:
        count = len(rows)
    lastrowid = getattr(res, "lastrowid", None)
    return ExecResult(rowcount=count, lastrowid=lastrowid, rows=() if hide_rows else rows)


def measure_returning(db: Any, ret: tuple[str, ...], cols: Sequence[str]) -> tuple[str, ...]:
    """Add one RETURNING column on Postgres so multi-row writes report a real ``rowcount``."""
    if ret or db.dialect.name == "sqlite" or not db.dialect.supports_returning or not cols:
        return ret
    return (cols[0],)
