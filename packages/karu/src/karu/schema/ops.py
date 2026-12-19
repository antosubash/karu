"""Synchronous Alembic Operations adapters for Schema create/alter execution."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from karu.db.dialect import validate_identifier
from karu.db.errors import ForeignKeyViolationError
from karu.schema.blueprint import Blueprint
from karu.schema.columns import ColumnDef, IndexDef, compile_server_default

__all__ = [
    "VERIFY_PG_INDEX_SQL",
    "alter_postgres_sync",
    "alter_sqlite_sync",
    "concurrent_index_name",
    "concurrent_index_sql",
    "create_table_sync",
    "has_sync_alter_ops",
    "sqlite_has_referencing_fks",
    "sqlite_needs_rebuild",
    "verify_pg_index_row",
    "verify_sqlite_foreign_keys",
]

VERIFY_PG_INDEX_SQL = """
SELECT i.indisvalid, i.indisunique, t.relname AS table_name
FROM pg_class idx_cls
JOIN pg_index i ON i.indexrelid = idx_cls.oid
JOIN pg_class t ON t.oid = i.indrelid
JOIN pg_namespace n ON n.oid = idx_cls.relnamespace
WHERE idx_cls.relname = :idx_name
  AND n.nspname = current_schema()
""".strip()


def has_sync_alter_ops(bp: Blueprint) -> bool:
    return any(
        (
            bp.columns,
            bp.uniques,
            bp.foreign_keys,
            bp.checks,
            bp.dropped_columns,
            bp.renamed_columns,
            bp.dropped_indexes,
            bp.dropped_foreigns,
            [i for i in bp.indexes if not i.online],
        )
    )


def verify_pg_index_row(idx_name: str, table: str, unique: bool, row: Any) -> None:
    """Validate pg_index metadata after CREATE INDEX CONCURRENTLY."""
    from karu.db.errors import DBError

    if row is None:
        raise DBError(f"Concurrent index {idx_name!r} was not created.")
    if not row["indisvalid"]:
        raise DBError(f"Concurrent index {idx_name!r} is INVALID (indisvalid=false).")
    if row["table_name"] != table:
        raise DBError(
            f"Index {idx_name!r} belongs to table {row['table_name']!r}, expected {table!r}."
        )
    if bool(row["indisunique"]) != bool(unique):
        raise DBError(f"Index {idx_name!r} uniqueness mismatch (expected unique={unique}).")


def _idx_name(table: str, idx: IndexDef, *, prefix: str = "idx") -> str:
    return idx.name if idx.name else f"{prefix}_{table}_{'_'.join(idx.columns)}"


def _fk_name(table: str, cols: tuple[str, ...], name: str | None) -> str:
    return name or f"fk_{table}_{'_'.join(cols)}"


def _create_index(ops: Operations, table: str, idx: IndexDef, dialect_name: str) -> None:
    name = _idx_name(table, idx, prefix="uq" if idx.unique else "idx")
    kw: dict[str, Any] = {"unique": idx.unique}
    if idx.where:
        key = "postgresql_where" if dialect_name == "postgresql" else "sqlite_where"
        kw[key] = sa.text(idx.where)
    ops.create_index(name, table, list(idx.columns), **kw)


def _alter_kwargs(existing: dict[str, Any] | None, col: ColumnDef, dialect: str) -> dict[str, Any]:
    kw: dict[str, Any] = {
        "type_": col.compile_type(dialect),
        "nullable": col.is_nullable,
    }
    if existing is not None:
        kw["existing_type"] = existing["type"]
        kw["existing_nullable"] = existing.get("nullable", True)
        if existing.get("default") is not None:
            kw["existing_server_default"] = sa.text(str(existing["default"]))
    if col.has_default:
        kw["server_default"] = (
            compile_server_default(col.default_value, dialect)
            if col.default_value is not None
            else None
        )
    return kw


def create_table_sync(sync_conn: Any, bp: Blueprint, dialect_name: str) -> None:
    """Create a table with constraints and non-online indexes via local Operations."""
    ctx = MigrationContext.configure(sync_conn)
    ops = Operations(ctx)
    items: list[Any] = [col.to_sa_column(dialect_name) for col in bp.columns]
    if bp.primary_keys:
        items.append(sa.PrimaryKeyConstraint(*bp.primary_keys, name=bp.primary_name))
    for uq in bp.uniques:
        items.append(sa.UniqueConstraint(*uq.columns, name=_idx_name(bp.table, uq, prefix="uq")))
    for fk in bp.foreign_keys:
        items.append(
            sa.ForeignKeyConstraint(
                list(fk.columns),
                [f"{fk.ref_table}.{c}" for c in fk.ref_columns],
                name=_fk_name(bp.table, fk.columns, fk.name),
                ondelete=fk.on_delete,
                onupdate=fk.on_update,
            )
        )
    for chk in bp.checks:
        items.append(sa.CheckConstraint(chk.sql, name=chk.name))
    for col in bp.columns:
        if col.is_unique:
            items.append(
                sa.UniqueConstraint(col.name, name=col.unique_name or f"uq_{bp.table}_{col.name}")
            )
    ops.create_table(bp.table, *items)
    for col in bp.columns:
        if col.is_indexed:
            ops.create_index(col.index_name or f"idx_{bp.table}_{col.name}", bp.table, [col.name])
    for idx in bp.indexes:
        if not idx.online:
            _create_index(ops, bp.table, idx, dialect_name)


def sqlite_needs_rebuild(bp: Blueprint) -> bool:
    """Return True if a Blueprint requires SQLite batch table recreation."""
    return bool(
        bp.dropped_columns
        or bp.renamed_columns
        or bp.dropped_foreigns
        or bp.foreign_keys
        or bp.uniques
        or bp.checks
        or any(col.is_change for col in bp.columns)
    )


def sqlite_has_referencing_fks(sync_conn: Any, table: str) -> bool:
    """Return True if any other table defines a foreign key referencing table."""
    insp = sa.inspect(sync_conn)
    for other in insp.get_table_names():
        for fk in insp.get_foreign_keys(other):
            if fk.get("referred_table") == table:
                return True
    return False


def verify_sqlite_foreign_keys(sync_conn: Any, table: str) -> None:
    """Run PRAGMA foreign_key_check and raise ForeignKeyViolationError on any violation."""
    violations = sync_conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise ForeignKeyViolationError(
            f"Foreign key check failed after altering {table!r}: {violations!r}"
        )


def alter_sqlite_sync(sync_conn: Any, bp: Blueprint, *, defer_fk: bool = False) -> None:
    """Alter a SQLite table using batch_alter_table (optionally with defer_foreign_keys)."""
    existing_cols = {c["name"]: c for c in sa.inspect(sync_conn).get_columns(bp.table)}
    if defer_fk:
        sync_conn.exec_driver_sql("PRAGMA defer_foreign_keys = ON")
    ops = Operations(MigrationContext.configure(sync_conn))
    with ops.batch_alter_table(bp.table, recreate="auto") as batch_op:
        for idx_name in bp.dropped_indexes:
            batch_op.drop_index(idx_name)
        for fk_name in bp.dropped_foreigns:
            batch_op.drop_constraint(fk_name, type_="foreignkey")
        for col_name in bp.dropped_columns:
            batch_op.drop_column(col_name)
        for old_name, new_name in bp.renamed_columns:
            batch_op.alter_column(old_name, new_column_name=new_name)
        for col in bp.columns:
            if col.is_change:
                kw = _alter_kwargs(existing_cols.get(col.name), col, "sqlite")
                batch_op.alter_column(col.name, **kw)
            else:
                batch_op.add_column(col.to_sa_column("sqlite"))
        for uq in bp.uniques:
            batch_op.create_unique_constraint(
                _idx_name(bp.table, uq, prefix="uq"), list(uq.columns)
            )
        for fk in bp.foreign_keys:
            batch_op.create_foreign_key(
                _fk_name(bp.table, fk.columns, fk.name),
                fk.ref_table,
                list(fk.columns),
                list(fk.ref_columns),
                ondelete=fk.on_delete,
                onupdate=fk.on_update,
            )
        for chk in bp.checks:
            batch_op.create_check_constraint(chk.name or f"ck_{bp.table}", chk.sql)
    for col in bp.columns:
        if col.is_unique:
            ops.create_index(
                col.unique_name or f"uq_{bp.table}_{col.name}",
                bp.table,
                [col.name],
                unique=True,
            )
        if col.is_indexed:
            ops.create_index(col.index_name or f"idx_{bp.table}_{col.name}", bp.table, [col.name])
    for idx in bp.indexes:
        if not idx.online:
            _create_index(ops, bp.table, idx, "sqlite")


def alter_postgres_sync(sync_conn: Any, bp: Blueprint) -> None:
    """Alter a PostgreSQL table using native Alembic DDL operations."""
    ops = Operations(MigrationContext.configure(sync_conn))
    for idx_name in bp.dropped_indexes:
        ops.drop_index(idx_name, table_name=bp.table)
    for fk_name in bp.dropped_foreigns:
        ops.drop_constraint(fk_name, bp.table, type_="foreignkey")
    for col_name in bp.dropped_columns:
        ops.drop_column(bp.table, col_name)
    for old_name, new_name in bp.renamed_columns:
        ops.alter_column(bp.table, old_name, new_column_name=new_name)
    for col in bp.columns:
        if col.is_change:
            ops.alter_column(bp.table, col.name, **_alter_kwargs(None, col, "postgresql"))
        else:
            ops.add_column(bp.table, col.to_sa_column("postgresql"))
        if col.is_unique:
            ops.create_unique_constraint(
                col.unique_name or f"uq_{bp.table}_{col.name}", bp.table, [col.name]
            )
        if col.is_indexed:
            ops.create_index(col.index_name or f"idx_{bp.table}_{col.name}", bp.table, [col.name])
    for uq in bp.uniques:
        ops.create_unique_constraint(
            _idx_name(bp.table, uq, prefix="uq"), bp.table, list(uq.columns)
        )
    for fk in bp.foreign_keys:
        ops.create_foreign_key(
            _fk_name(bp.table, fk.columns, fk.name),
            bp.table,
            fk.ref_table,
            list(fk.columns),
            list(fk.ref_columns),
            ondelete=fk.on_delete,
            onupdate=fk.on_update,
        )
    for chk in bp.checks:
        ops.create_check_constraint(chk.name or f"ck_{bp.table}", bp.table, chk.sql)
    for idx in bp.indexes:
        if not idx.online:
            _create_index(ops, bp.table, idx, "postgresql")


def concurrent_index_name(table: str, idx: IndexDef) -> str:
    """Return the validated index name used for concurrent index creation/verification."""
    return validate_identifier(_idx_name(table, idx, prefix="uq" if idx.unique else "idx"))


def concurrent_index_sql(table: str, idx: IndexDef) -> str:
    """Build PostgreSQL CREATE [UNIQUE] INDEX CONCURRENTLY statement with validated identifiers."""
    name = concurrent_index_name(table, idx)
    cols = ", ".join(f'"{validate_identifier(c)}"' for c in idx.columns)
    unique_kw = "UNIQUE " if idx.unique else ""
    sql = f'CREATE {unique_kw}INDEX CONCURRENTLY IF NOT EXISTS "{name}" ON "{table}" ({cols})'
    if idx.where:
        sql += f" WHERE {idx.where}"
    return sql
