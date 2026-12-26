"""Synchronous Alembic Operations adapters for Schema create/alter execution."""

from __future__ import annotations

import zlib
from collections.abc import Collection, Iterable, Sequence
from typing import Any

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import NoSuchTableError

from karu.db.dialect import validate_identifier
from karu.db.errors import DBError, DialectCapabilityError
from karu.schema._sqlite_sql import unique_constraints
from karu.schema.blueprint import Blueprint
from karu.schema.columns import (
    CheckDef,
    ColumnDef,
    ForeignKeyDef,
    IndexDef,
    sql_text,
)

__all__ = [
    "VERIFY_PG_INDEX_SQL",
    "add_constraints",
    "alter_kwargs",
    "alter_postgres_sync",
    "check_alter",
    "check_create",
    "check_name",
    "column_uniques",
    "concurrent_index_name",
    "create_index_concurrently_sync",
    "create_indexes",
    "create_table_sync",
    "dropped_fk_names",
    "dropped_unique_names",
    "fk_name",
    "foreign_keys",
    "has_sync_alter_ops",
    "idx_name",
    "operations",
    "replaced_fk_names",
    "sa_column",
    "short_name",
    "stored_fk_names",
    "type_checks",
    "verify_pg_index_row",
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


def operations(sync_conn: Any) -> Operations:
    return Operations(MigrationContext.configure(sync_conn))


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
            bp.dropped_uniques,
            bp.dropped_foreigns,
            [i for i in bp.indexes if not i.online],
        )
    )


def verify_pg_index_row(idx_name: str, table: str, unique: bool, row: Any) -> None:
    """Validate pg_index metadata after CREATE INDEX CONCURRENTLY."""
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


def short_name(name: str) -> str:
    """Cut a generated name to the 63 characters PostgreSQL allows, keeping it unique."""
    return name if len(name) <= 63 else f"{name[:54]}_{_checksum(name)}"


def _checksum(text: str) -> str:
    return f"{zlib.crc32(text.encode()):08x}"


def idx_name(table: str, idx: IndexDef) -> str:
    return idx.name or short_name(
        f"{'uq' if idx.unique else 'idx'}_{table}_{'_'.join(idx.columns)}"
    )


def _create_index(ops: Operations, table: str, idx: IndexDef, dialect: str, **options: Any) -> None:
    if idx.where:
        options[f"{dialect}_where"] = sql_text(idx.where)
    ops.create_index(idx_name(table, idx), table, list(idx.columns), unique=idx.unique, **options)


def fk_name(table: str, cols: Sequence[str], name: str | None = None) -> str:
    return name or short_name(f"fk_{table}_{'_'.join(cols)}")


def sa_column(table: str, col: ColumnDef, dialect: str) -> sa.Column[Any]:
    return col.to_sa_column(dialect, fk_name=fk_name(table, (col.name,)))


def column_uniques(bp: Blueprint) -> list[IndexDef]:
    return [IndexDef((c.name,), c.unique_name, unique=True) for c in bp.columns if c.is_unique]


def create_indexes(ops: Operations, bp: Blueprint, dialect: str) -> None:
    """Create the blueprint's indexes, except the ``online`` ones that run on their own."""
    on_columns = [IndexDef((c.name,), c.index_name) for c in bp.columns if c.is_indexed]
    for idx in (*on_columns, *(i for i in bp.indexes if not i.online)):
        _create_index(ops, bp.table, idx, dialect)


def alter_kwargs(existing: dict[str, Any] | None, col: ColumnDef, dialect: str) -> dict[str, Any]:
    kw: dict[str, Any] = {
        "type_": col.compile_type(dialect),
        "nullable": col.is_nullable,
    }
    if existing is not None:
        kw["existing_type"] = existing["type"]
        kw["existing_nullable"] = existing.get("nullable", True)
        if existing.get("default") is not None:
            kw["existing_server_default"] = sql_text(str(existing["default"]))
    if col.using is not None and dialect == "postgresql":
        kw["postgresql_using"] = col.using.replace("%", "%%")  # psycopg reads "%" itself
    if col.has_default:
        kw["server_default"] = col.server_default(dialect)
    return kw


def _check_rules(bp: Blueprint, columns: Collection[str], *, any_case: bool = False) -> None:
    """Refuse a key, unique rule or index on a column that the table doesn't have."""
    known = {name.lower() for name in columns} if any_case else {*columns}
    keys = [(fk.columns, "foreign") for fk in bp.foreign_keys]
    rules = [(rule.columns, "unique") for rule in bp.uniques]
    indexes = [(idx.columns, "index") for idx in bp.indexes]
    for used, method in ((bp.primary_keys, "primary"), *rules, *indexes, *keys):
        for name in used:
            if (name.lower() if any_case else name) not in known:
                hint = "" if method == "foreign" else " To name the rule, pass name=."
                raise DBError(
                    f"{method}() on table {bp.table!r} uses {name!r}, which is not one of its "
                    f"columns ({', '.join(columns)}).{hint}"
                )


def check_create(bp: Blueprint, dialect: str) -> None:
    """Refuse what a new table can't have, before the database gets half of it."""
    changes = {
        "drop_column()": bp.dropped_columns,
        "rename_column()": bp.renamed_columns,
        "drop_index()": bp.dropped_indexes,
        "drop_unique()": bp.dropped_uniques,
        "drop_foreign()": bp.dropped_foreigns,
        "change()": [col for col in bp.columns if col.is_change],
    }
    if used := [name for name, found in changes.items() if found]:
        raise ValueError(
            f"create({bp.table!r}) can't use {', '.join(used)}; change a table with alter()."
        )
    _check_rules(bp, [col.name for col in bp.columns], any_case=dialect == "sqlite")


def check_alter(sync_conn: Any, bp: Blueprint) -> None:
    """Refuse columns that the table doesn't have, with the same message on every database."""
    any_case = sync_conn.dialect.name == "sqlite"
    try:
        columns = [col["name"] for col in sa.inspect(sync_conn).get_columns(bp.table)]
    except NoSuchTableError:
        raise DBError(f"alter({bp.table!r}): no such table: {bp.table}") from None

    def find(name: str, method: str) -> int:
        if any_case and method == "rename_column":  # which SQLite does itself
            name = next((col for col in columns if col.lower() == name.lower()), name)
        if name not in columns:
            raise DBError(
                f"{method}({name!r}): table {bp.table!r} has no such column. "
                f"It has {', '.join(columns)}."
            )
        return columns.index(name)

    for name in bp.dropped_columns:
        del columns[find(name, "drop_column")]
    for old, new in bp.renamed_columns:
        columns[find(old, "rename_column")] = new
    for col in bp.columns:
        if col.is_change:
            find(col.name, "change")
        else:
            columns.append(col.name)
    _check_rules(bp, columns, any_case=any_case)


def create_table_sync(sync_conn: Any, bp: Blueprint, dialect_name: str) -> None:
    """Create a table with constraints and non-online indexes via local Operations."""
    check_create(bp, dialect_name)
    ops = operations(sync_conn)
    items: list[Any] = [sa_column(bp.table, col, dialect_name) for col in bp.columns]
    if bp.primary_keys:
        items.append(sa.PrimaryKeyConstraint(*bp.primary_keys, name=bp.primary_name))
    for uq in (*bp.uniques, *column_uniques(bp)):
        items.append(sa.UniqueConstraint(*uq.columns, name=idx_name(bp.table, uq)))
    for fk in bp.foreign_keys:
        items.append(
            sa.ForeignKeyConstraint(
                list(fk.columns),
                [f"{fk.ref_table}.{c}" for c in fk.ref_columns],
                name=fk_name(bp.table, fk.columns, fk.name),
                ondelete=fk.on_delete,
                onupdate=fk.on_update,
            )
        )
    for chk in (*bp.checks, *(type_checks(bp.columns) if dialect_name == "sqlite" else ())):
        items.append(sa.CheckConstraint(sql_text(chk.sql), name=check_name(bp.table, chk)))
    # Or SQLite gives the id of a deleted row to the next one.
    ids = any(
        col.is_autoincrement and tuple(bp.primary_keys) in ((), (col.name,)) for col in bp.columns
    )
    ops.create_table(bp.table, *items, sqlite_autoincrement=ids)
    create_indexes(ops, bp, dialect_name)


def foreign_keys(bp: Blueprint) -> list[ForeignKeyDef]:
    """Return the keys to add to an existing table, with those declared on changed columns."""
    return [*bp.foreign_keys, *(c.fk_ref for c in bp.columns if c.is_change and c.fk_ref)]


def stored_fk_names(
    table: str, keys: Sequence[tuple[str | None, Sequence[str]]]
) -> list[tuple[str, Sequence[str]]]:
    """Name each existing key, given as (name, columns). SQLite keeps some without a name."""
    taken = {name for name, _ in keys}
    out: list[tuple[str, Sequence[str]]] = []
    for name, columns in keys:
        generated = fk_name(table, columns)
        if generated in taken:  # by a key whose column was renamed
            generated = short_name(f"{generated}_2")
        out.append((name or generated, columns))
    return out


def _existing_keys(conn: Any, table: str) -> list[tuple[str, Sequence[str]]]:
    keys = sa.inspect(conn).get_foreign_keys(table)
    return stored_fk_names(table, [(fk["name"], fk["constrained_columns"]) for fk in keys])


def replaced_fk_names(conn: Any, bp: Blueprint) -> list[str]:
    """Return the existing keys that a changed column declares again."""
    changed = [[c.name] for c in bp.columns if c.is_change and c.fk_ref]
    if not changed:
        return []
    return [name for name, columns in _existing_keys(conn, bp.table) if columns in changed]


def dropped_fk_names(conn: Any, bp: Blueprint) -> list[str]:
    """Return the stored names of the keys to drop, except those that go with their column.

    A key that was created without a name is also found by the one ``fk_name()`` gives.
    """
    if not bp.dropped_foreigns:
        return []
    keys = _existing_keys(conn, bp.table)
    stored = {fk_name(bp.table, columns): name for name, columns in keys}
    stored |= {name: name for name, _ in keys}
    gone = {name for name, columns in keys if {*columns} & {*bp.dropped_columns}}
    names = [(name, short_name(name)) for name in bp.dropped_foreigns]
    found = [stored.get(name) or stored.get(short, short) for name, short in names]
    return [name for name in found if name not in gone]


def dropped_unique_names(conn: Any, bp: Blueprint) -> tuple[list[str], list[str]]:
    """Return the constraints and the indexes among the unique rules to drop.

    Those that go with their column are left out. A unique rule on a new table is a constraint.
    SQLite gets an index if a column's rule is added later.
    """
    if not bp.dropped_uniques:
        return [], []
    gone = {*bp.dropped_columns}
    rules = {rule["name"]: rule["column_names"] for rule in unique_constraints(conn, bp.table)}
    indexes = {
        idx["name"]: idx["column_names"]
        for idx in sa.inspect(conn).get_indexes(bp.table)
        if idx["unique"] and idx["name"] not in rules
    }
    constraints: list[str] = []
    dropped: list[str] = []
    for given in bp.dropped_uniques:
        found = rules | indexes
        name = given if given in found else short_name(given)
        if name in found:
            if not gone & {*found[name]}:
                (constraints if name in rules else dropped).append(name)
        else:
            names = ", ".join(sorted(str(rule) for rule in found)) or "none"
            raise DBError(
                f"drop_unique({given!r}): table {bp.table!r} has no such unique rule. "
                f"Its unique rules: {names}."
            )
    return constraints, dropped


def type_checks(columns: Iterable[ColumnDef]) -> list[CheckDef]:
    return [check for col in columns if (check := col.sqlite_check()) is not None]


def check_name(table: str, chk: CheckDef) -> str:
    """Name an unnamed check after its SQL, so that several on one table don't collide."""
    return chk.name or short_name(f"ck_{table}_{_checksum(chk.sql)}")


def add_constraints(ops: Any, bp: Blueprint, uniques: Sequence[IndexDef], *table: str) -> None:
    """Add constraints to an existing table.

    ``ops`` is Alembic's ``Operations``, which needs the name of the ``table``, or a batch, which
    knows its own.
    """
    if bp.primary_keys:
        ops.create_primary_key(bp.primary_name or f"pk_{bp.table}", *table, list(bp.primary_keys))
    for uq in uniques:
        ops.create_unique_constraint(idx_name(bp.table, uq), *table, list(uq.columns))
    for fk in foreign_keys(bp):
        ops.create_foreign_key(
            fk_name(bp.table, fk.columns, fk.name),
            *table,
            fk.ref_table,
            list(fk.columns),
            list(fk.ref_columns),
            ondelete=fk.on_delete,
            onupdate=fk.on_update,
        )
    for chk in bp.checks:
        ops.create_check_constraint(check_name(bp.table, chk), *table, sql_text(chk.sql))


def alter_postgres_sync(sync_conn: Any, bp: Blueprint) -> None:
    """Alter a PostgreSQL table using native Alembic DDL operations."""
    check_alter(sync_conn, bp)
    ops = operations(sync_conn)
    unique_constraints, unique_indexes = dropped_unique_names(sync_conn, bp)
    for name in (*bp.dropped_indexes, *unique_indexes):
        ops.drop_index(short_name(name), table_name=bp.table)
    for name in unique_constraints:
        ops.drop_constraint(name, bp.table, type_="unique")
    for name in dropped_fk_names(sync_conn, bp):
        ops.drop_constraint(name, bp.table, type_="foreignkey")
    for col_name in bp.dropped_columns:
        ops.drop_column(bp.table, col_name)
    for old_name, new_name in bp.renamed_columns:
        ops.alter_column(bp.table, old_name, new_column_name=new_name)
    for name in replaced_fk_names(sync_conn, bp):
        ops.drop_constraint(name, bp.table, type_="foreignkey")
    for col in bp.columns:
        if col.is_change and col.generated_expr is not None:
            raise DialectCapabilityError(
                f"PostgreSQL can't change the expression of {col.name!r}; drop the column and "
                "add it again."
            )
        if col.is_change:
            ops.alter_column(bp.table, col.name, **alter_kwargs(None, col, "postgresql"))
        else:
            ops.add_column(bp.table, sa_column(bp.table, col, "postgresql"))
    add_constraints(ops, bp, (*bp.uniques, *column_uniques(bp)), bp.table)
    create_indexes(ops, bp, "postgresql")


def concurrent_index_name(table: str, idx: IndexDef) -> str:
    """Return the validated index name used for concurrent index creation/verification."""
    return validate_identifier(idx_name(table, idx))


def create_index_concurrently_sync(sync_conn: Any, table: str, idx: IndexDef) -> None:
    """Create a PostgreSQL index with ``CONCURRENTLY`` (the connection must be in autocommit)."""
    _create_index(
        operations(sync_conn),
        table,
        idx,
        "postgresql",
        if_not_exists=True,
        postgresql_concurrently=True,
    )
