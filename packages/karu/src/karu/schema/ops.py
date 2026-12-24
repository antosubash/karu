"""Synchronous Alembic Operations adapters for Schema create/alter execution."""

from __future__ import annotations

import contextlib
import zlib
from collections.abc import Generator, Sequence
from typing import Any

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import BatchOperations, Operations

from karu.db.dialect import validate_identifier
from karu.db.errors import ForeignKeyViolationError
from karu.schema.blueprint import Blueprint
from karu.schema.columns import (
    CheckDef,
    ColumnDef,
    ForeignKeyDef,
    IndexDef,
    escape_colons,
    sql_text,
)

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
            bp.primary_keys,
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


def _idx_name(table: str, idx: IndexDef) -> str:
    return idx.name or f"{'uq' if idx.unique else 'idx'}_{table}_{'_'.join(idx.columns)}"


#: The name ``_fk_name`` gives, for SQLite keys that were created without one.
_FK_NAMING = "fk_%(table_name)s_%(column_0_N_name)s"


def _fk_name(table: str, cols: tuple[str, ...], name: str | None = None) -> str:
    return name or f"fk_{table}_{'_'.join(cols)}"


def _sa_column(table: str, col: ColumnDef, dialect: str) -> sa.Column[Any]:
    return col.to_sa_column(dialect, fk_name=_fk_name(table, (col.name,)))


def _column_uniques(bp: Blueprint) -> list[IndexDef]:
    return [IndexDef((c.name,), c.unique_name, unique=True) for c in bp.columns if c.is_unique]


def _create_indexes(ops: Operations, bp: Blueprint, dialect: str) -> None:
    """Create the blueprint's indexes, except the ``online`` ones that run on their own."""
    on_columns = [IndexDef((c.name,), c.index_name) for c in bp.columns if c.is_indexed]
    for idx in (*on_columns, *(i for i in bp.indexes if not i.online)):
        kw: dict[str, Any] = {"unique": idx.unique}
        if idx.where:
            kw[f"{dialect}_where"] = sql_text(idx.where)
        ops.create_index(_idx_name(bp.table, idx), bp.table, list(idx.columns), **kw)


def _alter_kwargs(existing: dict[str, Any] | None, col: ColumnDef, dialect: str) -> dict[str, Any]:
    kw: dict[str, Any] = {
        "type_": col.compile_type(dialect),
        "nullable": col.is_nullable,
    }
    if existing is not None:
        kw["existing_type"] = existing["type"]
        kw["existing_nullable"] = existing.get("nullable", True)
        if existing.get("default") is not None:
            kw["existing_server_default"] = sql_text(str(existing["default"]))
    if col.has_default:
        kw["server_default"] = col.server_default()
    return kw


def create_table_sync(sync_conn: Any, bp: Blueprint, dialect_name: str) -> None:
    """Create a table with constraints and non-online indexes via local Operations."""
    ctx = MigrationContext.configure(sync_conn)
    ops = Operations(ctx)
    items: list[Any] = [_sa_column(bp.table, col, dialect_name) for col in bp.columns]
    if bp.primary_keys:
        items.append(sa.PrimaryKeyConstraint(*bp.primary_keys, name=bp.primary_name))
    for uq in (*bp.uniques, *_column_uniques(bp)):
        items.append(sa.UniqueConstraint(*uq.columns, name=_idx_name(bp.table, uq)))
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
        items.append(sa.CheckConstraint(sql_text(chk.sql), name=chk.name))
    ops.create_table(bp.table, *items)
    _create_indexes(ops, bp, dialect_name)


def _sqlite_adds_natively(col: ColumnDef) -> bool:
    """Return True if SQLite's own ADD COLUMN accepts the column, so no rebuild is needed."""
    if col.is_change or col.is_primary:
        return False
    if col.generated_expr is not None:
        return not col.generated_stored
    has_default = col.has_default and col.default_value is not None
    return not (has_default and col.fk_ref) if has_default else col.is_nullable


def _sqlite_rebuilds_to_drop(bp: Blueprint) -> bool:
    return bool(bp.dropped_columns or bp.dropped_foreigns)


def _sqlite_rebuilds_to_add(bp: Blueprint) -> bool:
    return bool(
        bp.primary_keys
        or bp.foreign_keys
        or bp.uniques
        or bp.checks
        or any(not _sqlite_adds_natively(col) for col in bp.columns)
    )


def sqlite_needs_rebuild(bp: Blueprint) -> bool:
    """Return True if a Blueprint requires SQLite batch table recreation."""
    return _sqlite_rebuilds_to_drop(bp) or _sqlite_rebuilds_to_add(bp)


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


@contextlib.contextmanager
def _sqlite_rebuild(
    ops: Operations, conn: Any, bp: Blueprint, *, dropped: Sequence[str] = ()
) -> Generator[BatchOperations]:
    """Recreate a table through Alembic, keeping what reflection loses or changes.

    That is indexes, triggers, checks and generated columns. Indexes on a ``dropped`` column go
    with it, as they do on PostgreSQL.
    """
    table = bp.table
    replay = _sqlite_take_indexes_and_triggers(conn, table, dropped)
    inspector = sa.inspect(conn)
    checks = inspector.get_check_constraints(table)
    # Views and other tables' triggers name this table while it is briefly missing.
    conn.exec_driver_sql("PRAGMA legacy_alter_table = ON")
    try:
        with ops.batch_alter_table(
            table,
            recreate="always",
            table_args=tuple(
                sa.CheckConstraint(sql_text(c["sqltext"])) for c in checks if not c["name"]
            ),
            reflect_kwargs={"listeners": [("column_reflect", _keep_default_colons)]},
            naming_convention={"fk": _FK_NAMING},
        ) as batch:
            for check in checks:
                if check["name"]:  # reflected as text in which ":name" is a parameter
                    batch.drop_constraint(check["name"], type_="check")
                    batch.create_check_constraint(check["name"], sql_text(check["sqltext"]))
            skip = {*dropped, *(col.name for col in bp.columns)}
            for col in inspector.get_columns(table):
                computed = col.get("computed")
                if computed is None or col["name"] in skip:
                    continue
                # SQLite refuses to copy a generated column, so it is added again instead.
                batch.drop_column(col["name"])
                expr = sa.Computed(sql_text(computed["sqltext"]), persisted=computed["persisted"])
                batch.add_column(
                    sa.Column(col["name"], col["type"], expr, nullable=col["nullable"])
                )
            yield batch
    finally:
        conn.exec_driver_sql("PRAGMA legacy_alter_table = OFF")
    for sql in replay:
        conn.exec_driver_sql(sql)


def _keep_default_colons(_inspector: Any, _table: Any, column: Any) -> None:
    """Escape a reflected default, which SQLAlchemy reads as text with ``:name`` parameters."""
    if isinstance(column.get("default"), str):
        column["default"] = escape_colons(column["default"])


def _quote(name: str) -> str:
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _sqlite_take_indexes_and_triggers(conn: Any, table: str, dropped: Sequence[str]) -> list[str]:
    """Drop a table's indexes and triggers, and return the SQL that creates them again."""
    objects = conn.exec_driver_sql(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE tbl_name = ? AND type IN ('index', 'trigger') AND sql IS NOT NULL",
        (table,),
    ).fetchall()
    replay: list[str] = []
    for kind, name, sql in objects:
        columns = conn.exec_driver_sql("SELECT name FROM pragma_index_info(?)", (name,)).scalars()
        if kind == "trigger" or not set(columns) & set(dropped):
            replay.append(sql)
        conn.exec_driver_sql(f"DROP {kind} {_quote(name)}")
    return replay


def alter_sqlite_sync(sync_conn: Any, bp: Blueprint, *, defer_fk: bool = False) -> None:
    """Alter a SQLite table natively where SQLite can, and by rebuilding it where it can't."""
    if defer_fk:
        sync_conn.exec_driver_sql("PRAGMA defer_foreign_keys = ON")
    ops = Operations(MigrationContext.configure(sync_conn))
    for idx_name in bp.dropped_indexes:
        ops.drop_index(idx_name, table_name=bp.table)
    if _sqlite_rebuilds_to_drop(bp):
        with _sqlite_rebuild(ops, sync_conn, bp, dropped=bp.dropped_columns) as batch:
            for fk_name in bp.dropped_foreigns:
                batch.drop_constraint(fk_name, type_="foreignkey")
            for col_name in bp.dropped_columns:
                batch.drop_column(col_name)
    for old_name, new_name in bp.renamed_columns:
        # Unlike a rebuild, this also updates checks, indexes, triggers and other tables' keys.
        sync_conn.exec_driver_sql(
            f"ALTER TABLE {_quote(bp.table)} RENAME COLUMN {_quote(old_name)} TO {_quote(new_name)}"
        )
    for col in bp.columns:
        if _sqlite_adds_natively(col):
            ops.add_column(bp.table, _sa_column(bp.table, col, "sqlite"), inline_references=True)
    if _sqlite_rebuilds_to_add(bp):
        _sqlite_add_by_rebuild(ops, sync_conn, bp)
    for uq in _column_uniques(bp):
        ops.create_index(_idx_name(bp.table, uq), bp.table, list(uq.columns), unique=True)
    _create_indexes(ops, bp, "sqlite")


def _sqlite_add_by_rebuild(ops: Operations, conn: Any, bp: Blueprint) -> None:
    existing = {c["name"]: c for c in sa.inspect(conn).get_columns(bp.table)}
    with _sqlite_rebuild(ops, conn, bp) as batch:
        for col in bp.columns:
            if col.is_change:
                batch.alter_column(col.name, **_alter_kwargs(existing.get(col.name), col, "sqlite"))
            elif not _sqlite_adds_natively(col):
                batch.add_column(_sa_column(bp.table, col, "sqlite"))
        if bp.primary_keys:
            batch.create_primary_key(bp.primary_name or f"pk_{bp.table}", list(bp.primary_keys))
        for uq in bp.uniques:
            batch.create_unique_constraint(_idx_name(bp.table, uq), list(uq.columns))
        for fk in _foreign_keys(bp):
            batch.create_foreign_key(
                _fk_name(bp.table, fk.columns, fk.name),
                fk.ref_table,
                list(fk.columns),
                list(fk.ref_columns),
                ondelete=fk.on_delete,
                onupdate=fk.on_update,
            )
        for chk in bp.checks:
            batch.create_check_constraint(_check_name(bp.table, chk), sql_text(chk.sql))


def _foreign_keys(bp: Blueprint) -> list[ForeignKeyDef]:
    """Return the keys to add to an existing table, with those declared on changed columns."""
    return [*bp.foreign_keys, *(c.fk_ref for c in bp.columns if c.is_change and c.fk_ref)]


def _check_name(table: str, chk: CheckDef) -> str:
    """Name an unnamed check after its SQL, so that several on one table don't collide."""
    return chk.name or f"ck_{table}_{zlib.crc32(chk.sql.encode()):08x}"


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
            ops.add_column(bp.table, _sa_column(bp.table, col, "postgresql"))
    if bp.primary_keys:
        ops.create_primary_key(bp.primary_name or f"pk_{bp.table}", bp.table, list(bp.primary_keys))
    for uq in (*bp.uniques, *_column_uniques(bp)):
        ops.create_unique_constraint(_idx_name(bp.table, uq), bp.table, list(uq.columns))
    for fk in _foreign_keys(bp):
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
        ops.create_check_constraint(_check_name(bp.table, chk), bp.table, sql_text(chk.sql))
    _create_indexes(ops, bp, "postgresql")


def concurrent_index_name(table: str, idx: IndexDef) -> str:
    """Return the validated index name used for concurrent index creation/verification."""
    return validate_identifier(_idx_name(table, idx))


def concurrent_index_sql(table: str, idx: IndexDef) -> str:
    """Build PostgreSQL CREATE [UNIQUE] INDEX CONCURRENTLY statement with validated identifiers."""
    name = concurrent_index_name(table, idx)
    cols = ", ".join(f'"{validate_identifier(c)}"' for c in idx.columns)
    unique_kw = "UNIQUE " if idx.unique else ""
    sql = f'CREATE {unique_kw}INDEX CONCURRENTLY IF NOT EXISTS "{name}" ON "{table}" ({cols})'
    if idx.where:
        sql += f" WHERE {idx.where}"
    return sql
