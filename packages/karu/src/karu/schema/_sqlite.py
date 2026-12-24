"""SQLite table changes: its own ALTER TABLE where that works, a rebuild where it doesn't."""

from __future__ import annotations

import contextlib
import re
from collections import Counter
from collections.abc import Generator, Sequence
from typing import Any

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import BatchOperations, Operations
from sqlalchemy.exc import OperationalError

from karu.db.errors import DialectCapabilityError
from karu.schema.blueprint import Blueprint
from karu.schema.columns import ColumnDef, escape_colons, sql_text
from karu.schema.ops import (
    add_constraints,
    alter_kwargs,
    column_uniques,
    create_indexes,
    dropped_fk_names,
    idx_name,
    replaced_fk_names,
    sa_column,
    short_name,
)

__all__ = [
    "alter_sqlite_sync",
    "sqlite_foreign_key_violations",
    "sqlite_has_referencing_fks",
    "sqlite_needs_rebuild",
]

#: The name ``fk_name`` gives, for keys that were created without one.
_FK_NAMING = "fk_%(table_name)s_%(column_0_N_name)s"


def _adds_natively(col: ColumnDef) -> bool:
    """Return True if SQLite's own ADD COLUMN accepts the column, so no rebuild is needed."""
    if col.is_change or col.is_primary:
        return False
    if col.generated_expr is not None:
        return not col.generated_stored
    has_default = col.has_default and col.default_value is not None
    return not (has_default and col.fk_ref) if has_default else col.is_nullable


def _rebuilds_to_drop(bp: Blueprint) -> bool:
    return bool(bp.dropped_columns or bp.dropped_foreigns)


def _rebuilds_to_add(bp: Blueprint) -> bool:
    return bool(
        bp.primary_keys
        or bp.foreign_keys
        or bp.uniques
        or bp.checks
        or any(not _adds_natively(col) for col in bp.columns)
    )


def sqlite_needs_rebuild(bp: Blueprint) -> bool:
    """Return True if a Blueprint requires SQLite batch table recreation."""
    return _rebuilds_to_drop(bp) or _rebuilds_to_add(bp)


def sqlite_has_referencing_fks(sync_conn: Any, table: str) -> bool:
    """Return True if any table defines a foreign key referencing table."""
    insp = sa.inspect(sync_conn)
    for other in insp.get_table_names():
        for fk in insp.get_foreign_keys(other):
            if fk.get("referred_table") == table:
                return True
    return False


def sqlite_foreign_key_violations(conn: Any) -> Counter[tuple[str, tuple[Any, ...]]]:
    """Count the references to each missing row, as (table, key).

    These stay the same when a rebuild renumbers the rows and keys of the referencing table.
    """
    found: Counter[tuple[str, tuple[Any, ...]]] = Counter()
    for table in sa.inspect(conn).get_table_names():
        name = _quote(table)
        # A key to a column without a unique index raises an error, and fails every insert anyway.
        with contextlib.suppress(OperationalError):
            broken = conn.exec_driver_sql(f"PRAGMA foreign_key_check({name})").fetchall()
            keys: dict[int, list[str]] = {}
            for key in conn.exec_driver_sql(f"PRAGMA foreign_key_list({name})") if broken else ():
                keys.setdefault(key[0], []).append(key[3])
            for _, rowid, parent, key_id in broken:
                stmt = sa.select(*map(sa.column, keys[key_id])).select_from(sa.table(table))
                row = conn.execute(stmt.where(sa.literal_column("rowid") == rowid)).first()
                found[parent, tuple(row or ())] += 1
    return found


def _quote(name: str) -> str:
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _words(sql: str) -> set[str]:
    """Return the identifiers and keywords in ``sql``, in lower case, without its text."""
    return {word.lower() for word in re.findall(r"\w+", re.sub(r"'(?:[^']|'')*'", " ", sql))}


def _table_options(conn: Any, table: str) -> dict[str, Any]:
    """Return what reflection doesn't report about a table; refuse what can't be carried over."""
    sql = conn.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).scalar()
    words = _words(sql or "")
    if "collate" in words:
        raise DialectCapabilityError(
            f"Cannot rebuild SQLite table {table!r}: it has a COLLATE clause, which would be "
            "lost. Recreate the table with raw SQL instead."
        )
    return {"sqlite_autoincrement": "autoincrement" in words}


def _take_indexes_and_triggers(conn: Any, table: str, dropped: set[str]) -> list[str]:
    """Drop a table's indexes and triggers, and return the SQL that creates them again."""
    objects = conn.exec_driver_sql(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE tbl_name = ? AND type IN ('index', 'trigger') AND sql IS NOT NULL",
        (table,),
    ).fetchall()
    replay: list[str] = []
    for kind, name, sql in objects:
        # An index names its columns after "(", and a trigger anywhere after its own name.
        definition = sql.partition("(" if kind == "index" else name)[2]
        if not _words(definition) & dropped:
            replay.append(sql)
        elif kind == "trigger":
            raise DialectCapabilityError(
                f"Trigger {name!r} uses a column that is being dropped from {table!r}; drop the "
                "trigger first."
            )
        conn.exec_driver_sql(f"DROP {kind} {_quote(name)}")
    return replay


def _keep_default_colons(_inspector: Any, _table: Any, column: Any) -> None:
    """Escape a reflected default, which SQLAlchemy reads as text with ``:name`` parameters."""
    if isinstance(column.get("default"), str):
        column["default"] = escape_colons(column["default"])


@contextlib.contextmanager
def _rebuild(
    ops: Operations, conn: Any, bp: Blueprint, *, dropped: Sequence[str] = ()
) -> Generator[BatchOperations]:
    """Recreate a table through Alembic, keeping what reflection loses or changes.

    That is indexes, triggers, checks and generated columns. Indexes and checks on a ``dropped``
    column go with it, as they do on PostgreSQL.
    """
    table, gone = bp.table, {name.lower() for name in dropped}
    options = _table_options(conn, table)
    replay = _take_indexes_and_triggers(conn, table, gone)
    inspector = sa.inspect(conn)
    checks = [(c["name"], c["sqltext"]) for c in inspector.get_check_constraints(table)]
    kept = [(name, sql_text(sql)) for name, sql in checks if not _words(sql) & gone]
    # Views and other tables' triggers name this table while it is briefly missing.
    conn.exec_driver_sql("PRAGMA legacy_alter_table = ON")
    try:
        with ops.batch_alter_table(
            table,
            recreate="always",
            table_args=tuple(sa.CheckConstraint(sql) for name, sql in kept if not name),
            table_kwargs=options,
            reflect_kwargs={"listeners": [("column_reflect", _keep_default_colons)]},
            naming_convention={"fk": _FK_NAMING},
        ) as batch:
            # A reflected check is text in which ":name" is a parameter, so state them again.
            for name in (name for name, _ in checks if name):
                batch.drop_constraint(name, type_="check")
            for name, sql in kept:
                if name:
                    batch.create_check_constraint(name, sql)
            _add_generated_again(batch, inspector.get_columns(table), {*dropped, *_changed(bp)})
            yield batch
    finally:
        conn.exec_driver_sql("PRAGMA legacy_alter_table = OFF")
    for sql in replay:
        conn.exec_driver_sql(sql)
    if dropped:
        _check_views(conn, table)


def _check_views(conn: Any, table: str) -> None:
    """Refuse to leave a view behind that uses a dropped column."""
    views = conn.exec_driver_sql("SELECT name, sql FROM sqlite_master WHERE type = 'view'")
    for name, sql in views.fetchall():
        if table.lower() not in _words(sql):
            continue
        try:
            conn.execute(sa.select(sa.literal_column("*")).select_from(sa.table(name)).limit(0))
        except OperationalError as exc:
            raise DialectCapabilityError(
                f"View {name!r} no longer works after dropping columns from {table!r}; drop the "
                "view first."
            ) from exc


def _changed(bp: Blueprint) -> set[str]:
    return {col.name for col in bp.columns if col.is_change}


def _add_generated_again(batch: BatchOperations, columns: Sequence[Any], skip: set[str]) -> None:
    """Drop and add generated columns, as SQLite refuses to copy values into them."""
    for col in columns:
        computed = col.get("computed")
        if computed is None or col["name"] in skip:
            continue
        batch.drop_column(col["name"])
        expr = sa.Computed(sql_text(computed["sqltext"]), persisted=computed["persisted"])
        batch.add_column(sa.Column(col["name"], col["type"], expr, nullable=col["nullable"]))


def alter_sqlite_sync(sync_conn: Any, bp: Blueprint) -> None:
    """Alter a table in the order the PostgreSQL version does."""
    sync_conn.exec_driver_sql("PRAGMA defer_foreign_keys = ON")
    ops = Operations(MigrationContext.configure(sync_conn))
    for name in bp.dropped_indexes:
        exists = sync_conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)
        ).scalar()
        ops.drop_index(name if exists else short_name(name), table_name=bp.table)
    dropped_keys = dropped_fk_names(sync_conn, bp)
    if _rebuilds_to_drop(bp):
        with _rebuild(ops, sync_conn, bp, dropped=bp.dropped_columns) as batch:
            for name in dropped_keys:
                batch.drop_constraint(name, type_="foreignkey")
            for name in bp.dropped_columns:
                batch.drop_column(name)
    for old, new in bp.renamed_columns:
        # Unlike a rebuild, this also updates checks, indexes, triggers and other tables' keys.
        ops.alter_column(bp.table, old, new_column_name=new)
    for col in bp.columns:
        if _adds_natively(col):
            ops.add_column(bp.table, sa_column(bp.table, col, "sqlite"), inline_references=True)
    if _rebuilds_to_add(bp):
        _add_by_rebuild(ops, sync_conn, bp)
    for uq in column_uniques(bp):
        ops.create_index(idx_name(bp.table, uq), bp.table, list(uq.columns), unique=True)
    create_indexes(ops, bp, "sqlite")


def _add_by_rebuild(ops: Operations, conn: Any, bp: Blueprint) -> None:
    existing = {c["name"]: c for c in sa.inspect(conn).get_columns(bp.table)}
    replaced = replaced_fk_names(conn, bp)
    with _rebuild(ops, conn, bp) as batch:
        for name in replaced:
            batch.drop_constraint(name, type_="foreignkey")
        for col in bp.columns:
            current = existing.get(col.name)
            if col.is_change and not (col.generated_expr or (current or {}).get("computed")):
                batch.alter_column(col.name, **alter_kwargs(current, col, "sqlite"))
            elif not _adds_natively(col):
                if col.is_change:
                    batch.drop_column(col.name)
                batch.add_column(sa_column(bp.table, col, "sqlite"))
        add_constraints(batch, bp, bp.uniques)
