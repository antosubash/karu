"""Deterministic DDL schema dump and reload helpers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.schema import CreateIndex, CreateTable

from karu.db.connection import DB

__all__ = ["dump_schema", "load_schema_dump"]


def _split_sql_statements(sql: str) -> list[str]:
    statements: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    i = 0
    length = len(sql)
    while i < length:
        ch = sql[i]
        if ch == "-" and not in_single and not in_double and i + 1 < length and sql[i + 1] == "-":
            newline = sql.find("\n", i)
            if newline == -1:
                break
            i = newline + 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == ";" and not in_single and not in_double:
            stmt = "".join(current).strip()
            if stmt:
                statements.append(stmt)
            current.clear()
            i += 1
            continue
        current.append(ch)
        i += 1
    tail = "".join(current).strip()
    if tail:
        statements.append(tail)
    return statements


def _dump_sync(sync_conn: Any, exclude: frozenset[str]) -> str:
    metadata = sa.MetaData()
    metadata.reflect(bind=sync_conn)
    dialect = sync_conn.dialect
    blocks: list[str] = []
    for table in metadata.sorted_tables:
        if table.name in exclude:
            continue
        ddl = str(CreateTable(table).compile(dialect=dialect)).strip()
        blocks.append(f"{ddl};")
        for idx in sorted(table.indexes, key=lambda ix: ix.name or ""):
            idx_ddl = str(CreateIndex(idx).compile(dialect=dialect)).strip()
            blocks.append(f"{idx_ddl};")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


async def dump_schema(db: DB, *, exclude_tables: Sequence[str] = ("migrations",)) -> str:
    """Reflect tables and compile deterministic DDL for the active DB dialect."""
    exclude = frozenset(exclude_tables)
    return await db._run_read(
        lambda c: c.run_sync(lambda sc: _dump_sync(sc, exclude)),
        sql_hint="DUMP SCHEMA",
        force_writer=True,
    )


async def load_schema_dump(db: DB, sql: str) -> None:
    """Execute DDL statements from a schema dump sequentially."""
    statements = _split_sql_statements(sql)
    if not statements:
        return

    async def _run(conn: Any) -> None:
        for stmt in statements:
            await conn.exec_driver_sql(stmt)

    await db._run_write(_run, sql_hint="LOAD SCHEMA DUMP")
