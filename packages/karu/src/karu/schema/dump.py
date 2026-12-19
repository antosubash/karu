"""Deterministic DDL schema dump and reload helpers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.schema import CreateIndex, CreateTable

from karu.db.connection import DB
from karu.db.dialect import validate_identifier

__all__ = ["dump_schema", "load_schema_dump", "parse_dump_migrations"]

_MIGRATION_HEADER_PREFIX = "-- karu-migration: "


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


def parse_dump_migrations(sql: str) -> list[str]:
    """Extract migration baseline names embedded as '-- karu-migration: <name>' headers."""
    seen: set[str] = set()
    names: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith(_MIGRATION_HEADER_PREFIX):
            name = stripped.removeprefix(_MIGRATION_HEADER_PREFIX).strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names


def _dump_sync(sync_conn: Any, exclude: frozenset[str], migrations_table: str | None) -> str:
    metadata = sa.MetaData()
    metadata.reflect(bind=sync_conn)
    dialect = sync_conn.dialect
    blocks: list[str] = []
    if migrations_table and migrations_table in metadata.tables:
        mig_tbl = metadata.tables[migrations_table]
        rows = sync_conn.execute(sa.select(mig_tbl.c.name).order_by(mig_tbl.c.name)).fetchall()
        headers = [f"{_MIGRATION_HEADER_PREFIX}{row[0]}" for row in rows]
        if headers:
            blocks.append("\n".join(headers))
    for table in metadata.sorted_tables:
        if table.name in exclude:
            continue
        ddl = str(CreateTable(table).compile(dialect=dialect)).strip()
        blocks.append(f"{ddl};")
        for idx in sorted(table.indexes, key=lambda ix: ix.name or ""):
            idx_ddl = str(CreateIndex(idx).compile(dialect=dialect)).strip()
            blocks.append(f"{idx_ddl};")
    return "\n\n".join(blocks) + ("\n" if blocks else "")


async def dump_schema(
    db: DB,
    *,
    exclude_tables: Sequence[str] = ("migrations",),
    migrations_table: str | None = "migrations",
) -> str:
    """Reflect tables and compile deterministic DDL plus migration baseline headers."""
    exclude = frozenset(exclude_tables)
    mig_tbl = validate_identifier(migrations_table) if migrations_table else None
    return await db._run_read(
        lambda c: c.run_sync(lambda sc: _dump_sync(sc, exclude, mig_tbl)),
        sql_hint="DUMP SCHEMA",
        force_writer=True,
        retry_safe=True,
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
