"""Deterministic DDL schema dump and reload helpers."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from karu.db.connection import DB
from karu.db.dialect import VectorType, validate_identifier

__all__ = ["dump_schema", "load_schema_dump", "parse_dump_migrations"]

_MIGRATION_HEADER_PREFIX = "-- karu-migration: "


def _split_sqlite_statements(sql: str) -> list[str]:
    """Split a script at the semicolons that end a statement, not those in triggers or text."""
    statements: list[str] = []
    current = ""
    for part in sql.split(";"):
        current += f"{part};"
        if sqlite3.complete_statement(current):
            statements.append(current)
            current = ""
    return [*statements, current.removesuffix(";")]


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


def _sqlite_ddl(conn: Any, exclude: frozenset[str]) -> list[str]:
    """Return the DDL that SQLite keeps, which also covers views and triggers."""
    rows = conn.exec_driver_sql(
        "SELECT tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL "
        "AND name NOT LIKE 'sqlite!_%' ESCAPE '!' "
        "AND name NOT IN (SELECT name FROM pragma_table_list WHERE type = 'shadow') "
        "ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 WHEN 'view' THEN 2 ELSE 3 END, "
        "CASE type WHEN 'view' THEN rowid END, name"
    )
    # The SQL may end in a comment, which would swallow a ";" on the same line.
    return [
        f"{sql}\n;" if "--" in sql.splitlines()[-1] else f"{sql};"
        for table, sql in rows
        if table not in exclude
    ]


def _reflected_ddl(conn: Any, exclude: frozenset[str]) -> list[str]:
    metadata = sa.MetaData()
    metadata.reflect(bind=conn)
    # Without the driver's "%s" parameters, percent signs are written as they are.
    dialect = postgresql.dialect(paramstyle="named")
    blocks: list[str] = []
    for table in metadata.sorted_tables:
        if table.name in exclude:
            continue
        indexes = sorted(table.indexes, key=lambda ix: ix.name or "")
        for ddl in (CreateTable(table), *(CreateIndex(idx) for idx in indexes)):
            blocks.append(f"{str(ddl.compile(dialect=dialect)).strip()};")
        if any(isinstance(col.type, VectorType) for col in table.columns):
            blocks.insert(0, "CREATE EXTENSION IF NOT EXISTS vector;")
    return list(dict.fromkeys(blocks))


def _dump_sync(sync_conn: Any, exclude: frozenset[str], migrations_table: str | None) -> str:
    blocks: list[str] = []
    if migrations_table and sa.inspect(sync_conn).has_table(migrations_table):
        name = sa.column("name")
        rows = sync_conn.execute(
            sa.select(name).select_from(sa.table(migrations_table)).order_by(name)
        )
        headers = [f"{_MIGRATION_HEADER_PREFIX}{row[0]}" for row in rows]
        if headers:
            blocks.append("\n".join(headers))
    ddl = _sqlite_ddl if sync_conn.dialect.name == "sqlite" else _reflected_ddl
    blocks.extend(ddl(sync_conn, exclude))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


async def dump_schema(
    db: DB,
    *,
    exclude_tables: Sequence[str] = ("migrations",),
    migrations_table: str | None = "migrations",
) -> str:
    """Return deterministic DDL plus migration baseline headers.

    SQLite dumps everything in the database. PostgreSQL dumps tables and their indexes; views,
    triggers and functions are not included, so use ``pg_dump`` for those.
    """
    exclude = frozenset(exclude_tables)
    mig_tbl = validate_identifier(migrations_table) if migrations_table else None
    return await db._run_read(
        lambda c: c.run_sync(lambda sc: _dump_sync(sc, exclude, mig_tbl)),
        sql_hint="DUMP SCHEMA",
        force_writer=True,
        retry_safe=True,
    )


async def load_schema_dump(db: DB, sql: str) -> None:
    """Execute the DDL statements of a schema dump in one transaction."""
    # psycopg runs a whole script when it has no parameters; sqlite3 takes one statement at a time.
    statements = _split_sqlite_statements(sql) if db.dialect.name == "sqlite" else [sql]

    async def _run(conn: Any) -> None:
        for stmt in statements:
            if stmt.strip():
                await conn.exec_driver_sql(stmt, execution_options={"no_parameters": True})

    await db._run_write(_run, sql_hint="LOAD SCHEMA DUMP", undo_on_error=True)
    db.forget_column_types()
