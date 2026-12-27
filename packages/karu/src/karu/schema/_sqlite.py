"""SQLite table changes: its own ALTER TABLE where that works, a rebuild where it doesn't."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Generator, Sequence
from typing import Any, NamedTuple

import sqlalchemy as sa
from alembic.operations import BatchOperations, Operations
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import IntegrityError, OperationalError

from karu.db.errors import DialectCapabilityError
from karu.schema._sqlite_change import converted, invalid_values
from karu.schema._sqlite_sql import (
    columns_in,
    generated_expression,
    has_keyword,
    quote,
    table_sql,
    unique_constraints,
)
from karu.schema.blueprint import Blueprint
from karu.schema.columns import CheckDef, ColumnDef, escape_colons, sql_text
from karu.schema.ops import (
    add_constraints,
    alter_kwargs,
    check_alter,
    check_name,
    column_uniques,
    create_indexes,
    dropped_fk_names,
    dropped_unique_names,
    idx_name,
    operations,
    replaced_fk_names,
    sa_column,
    short_name,
    stored_fk_names,
    type_checks,
)

__all__ = [
    "alter_sqlite_sync",
    "sqlite_foreign_key_violations",
    "sqlite_has_referencing_fks",
    "sqlite_needs_rebuild",
]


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


def sqlite_needs_rebuild(conn: Any, bp: Blueprint) -> bool:
    """Return True if a Blueprint requires SQLite batch table recreation."""
    if _rebuilds_to_drop(bp) or _rebuilds_to_add(bp):
        return True
    constraints, _ = dropped_unique_names(conn, bp)
    return bool(constraints)


def sqlite_has_referencing_fks(sync_conn: Any, table: str) -> bool:
    """Return True if any table defines a foreign key referencing table."""
    insp = sa.inspect(sync_conn)
    for other in insp.get_table_names():
        for fk in insp.get_foreign_keys(other):
            if fk.get("referred_table") == table:
                return True
    return False


def sqlite_foreign_key_violations(conn: Any) -> list[str]:
    """Return a "child -> parent" line for each row whose parent is missing."""
    found: list[str] = []
    for table in sa.inspect(conn).get_table_names():
        try:
            broken = conn.exec_driver_sql(f"PRAGMA foreign_key_check({quote(table)})").fetchall()
        except OperationalError as exc:  # the parent has no unique index on the key's columns
            found.append(str(exc.orig))
        else:
            found += [f"{table} -> {parent}" for _, _, parent, _ in broken]
    return found


class _StoredKey(NamedTuple):
    columns: tuple[str, ...]
    on_delete: str | None
    on_update: str | None


def _foreign_keys(conn: Any, table: str) -> dict[int, _StoredKey]:
    keys: dict[int, _StoredKey] = {}
    for row in conn.exec_driver_sql(f"PRAGMA foreign_key_list({quote(table)})").mappings():
        before = keys[row["id"]].columns if row["id"] in keys else ()
        actions = (None if row[a] == "NO ACTION" else row[a] for a in ("on_delete", "on_update"))
        keys[row["id"]] = _StoredKey((*before, row["from"]), *actions)
    return keys


#: The name of a rule from ``ColumnDef.sqlite_check()``.
_TYPE_CHECK = re.compile(r"karu_\w+_is_(integer|boolean|float|decimal_\d+_\d+|string_\d+)")


def _never_reuses_ids(
    bp: Blueprint, sql: str, info: Sequence[Any], dropped: set[str], *, adds: bool
) -> bool:
    """Return True if the rebuilt table gets ``AUTOINCREMENT``, which needs an INTEGER key.

    A rebuild that only drops leaves the key as it is stored, whatever ``bp`` makes of it later.
    """
    key = {row["name"] for row in info if row["pk"]}
    if not adds:
        return has_keyword(sql, "autoincrement") and not {name.lower() for name in key} & dropped
    added = [col for col in bp.columns if col.is_primary and not col.is_change]
    changed = [col for col in bp.columns if col.is_change and col.name in key]
    if bp.primary_keys or len(key) + len(added) != 1:  # not a key of one column
        return False
    if any(col.is_autoincrement for col in (*added, *changed)):
        return True
    return has_keyword(sql, "autoincrement") and all(
        type(col.compile_type("sqlite")) is sa.Integer for col in changed
    )


def _last_id(conn: Any, table: str) -> int | None:
    """Return the highest id that SQLite gave so far, if it keeps it for this table."""
    if not has_keyword(table_sql(conn, table), "autoincrement"):
        return None
    given = "SELECT max(seq) FROM sqlite_sequence WHERE name = ?"
    return conn.exec_driver_sql(given, (table,)).scalar()


def _restore_last_id(conn: Any, table: str, last: int) -> None:
    if (now := _last_id(conn, table)) is not None:
        update = "UPDATE sqlite_sequence SET seq = ? WHERE name = ?"
        conn.exec_driver_sql(update, (max(now, last), table))
    elif has_keyword(table_sql(conn, table), "autoincrement"):  # it has no rows
        conn.exec_driver_sql("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, last))


def _reflect(
    conn: Any, bp: Blueprint, dropped: set[str], changed: set[str], *, adds: bool
) -> sa.Table:
    """Reflect a table for a rebuild, and correct what SQLAlchemy leaves out or misreads.

    Constraints that use a ``dropped`` column are left out, as PostgreSQL drops them too. So are
    the rules for the type of a ``changed`` column.
    """
    table = bp.table
    sql = table_sql(conn, table)
    if has_keyword(sql, "collate"):
        raise DialectCapabilityError(
            f"Cannot rebuild SQLite table {table!r}: it has a COLLATE clause, which would be "
            "lost. Recreate the table with raw SQL instead."
        )
    info = conn.exec_driver_sql(f"PRAGMA table_xinfo({quote(table)})").mappings().all()
    stored = {row["name"]: row["hidden"] == 3 for row in info}

    def fix_column(_inspector: Any, _table: Any, column: Any) -> None:
        # SQLAlchemy reads ":name" in a default as a parameter.
        if isinstance(column.get("default"), str):
            column["default"] = escape_colons(column["default"])
        if computed := column.get("computed"):
            computed["sqltext"] = sql_text(generated_expression(sql, column["name"]))
            computed["persisted"] = stored[column["name"]]

    found = sa.Table(
        table,
        sa.MetaData(),
        autoload_with=conn,
        resolve_fks=False,
        listeners=[("column_reflect", fix_column)],
        sqlite_autoincrement=_never_reuses_ids(bp, sql, info, dropped, adds=adds),
    )
    for const in list(found.constraints):
        if isinstance(const, sa.UniqueConstraint):
            found.constraints.remove(const)
    for rule in unique_constraints(conn, table):
        on = [found.c[name] for name in rule["column_names"]]
        found.append_constraint(sa.UniqueConstraint(*on, name=rule["name"]))
    for const in list(found.constraints):
        used = {col.name.lower() for col in getattr(const, "columns", ())}
        if isinstance(const, sa.CheckConstraint) or used & dropped:
            found.constraints.remove(const)
    for chk in sa.inspect(conn).get_check_constraints(table):
        used = columns_in(chk["sqltext"])
        name, rule = chk["name"], _TYPE_CHECK.fullmatch(chk["name"] or "")
        if rule:  # the column may have been renamed, and Alembic keeps one rule per name
            name = next(f"karu_{c}_is_{rule[1]}" for c in stored if c.lower() in used)
        if not used & dropped and not (rule and used & changed):
            check = sa.CheckConstraint(sql_text(chk["sqltext"]), name=name)
            found.append_constraint(check)
    actions = {key.columns: key for key in _foreign_keys(conn, table).values()}
    keys = list(found.foreign_key_constraints)
    names = stored_fk_names(table, [(str(k.name) if k.name else None, k.column_keys) for k in keys])
    for key, (name, columns) in zip(keys, names, strict=True):
        stored_key = actions[tuple(columns)]
        key.name, key.ondelete, key.onupdate = name, stored_key.on_delete, stored_key.on_update
    return found


def _take_indexes_and_triggers(conn: Any, table: str, dropped: set[str]) -> list[str]:
    """Drop a table's indexes and triggers, and return the SQL that creates them again.

    Indexes on a ``dropped`` column are left out.
    """
    objects = conn.exec_driver_sql(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE tbl_name = ? AND type IN ('index', 'trigger') AND sql IS NOT NULL",
        (table,),
    ).fetchall()
    replay: list[str] = []
    for kind, name, sql in objects:
        columns = columns_in(sql.partition("(")[2]) if kind == "index" else set()
        if not columns & dropped:
            replay.append(sql)
        conn.exec_driver_sql(f"DROP {kind} {quote(name)}")
    return replay


@contextlib.contextmanager
def _rebuild(
    ops: Operations, conn: Any, bp: Blueprint, *, dropped: Sequence[str] = (), adds: bool = False
) -> Generator[tuple[BatchOperations, sa.Table]]:
    """Recreate a table through Alembic, and drop the ``dropped`` columns from it.

    The new table has them without constraints, so that SQLite can drop them itself. It refuses
    to when a view, a trigger or a generated column uses one. Yields the table as it was, too.
    """
    table, gone = bp.table, {name.lower() for name in dropped}
    last_id = _last_id(conn, table)
    replay = _take_indexes_and_triggers(conn, table, gone)
    changes = {col.name: col for col in bp.columns if col.is_change}
    changed = {*changes}
    current = _reflect(conn, bp, gone, {name.lower() for name in changed}, adds=adds)

    def cast(column: sa.Column[Any], transfer: dict[str, Any], _type: Any) -> None:
        new = changes[column.name]
        transfer["expr"] = converted(conn, table, column, new, transfer["expr"])

    ops.impl.cast_for_batch_migrate = cast  # ty: ignore[invalid-assignment]
    # Views and other tables' triggers name this table while it is briefly missing.
    conn.exec_driver_sql("PRAGMA legacy_alter_table = ON")
    try:
        with ops.batch_alter_table(table, recreate="always", copy_from=current) as batch:
            for col in current.columns:
                # SQLite refuses to copy values into generated columns, so add those again.
                if col.computed is not None and col.name not in {*dropped, *changed}:
                    batch.drop_column(col.name)
                    batch.add_column(col._copy())
            for name in dropped:
                batch.drop_column(name)
                batch.add_column(sa.Column(name, sa.Integer()))
            yield batch, current
    except IntegrityError as exc:
        rule = re.search(r"karu_(\w+)_is_(\w+)", str(exc.orig))
        if rule is None or rule[1] not in changed:
            raise
        raise invalid_values(table, rule[1], changes[rule[1]].described) from exc
    finally:
        conn.exec_driver_sql("PRAGMA legacy_alter_table = OFF")
    if last_id is not None:
        _restore_last_id(conn, table, last_id)
    for sql in replay:
        conn.exec_driver_sql(sql)
    for name in dropped:
        ops.drop_column(table, name)


class _CheckedType(sa.types.UserDefinedType[Any]):
    """A type and its rule, because Alembic adds a column without its CHECK constraint."""

    def __init__(self, type_: sa.types.TypeEngine[Any], check: CheckDef) -> None:
        self.type_, self.check = type_, check

    def get_col_spec(self, **_kw: Any) -> str:
        declared = self.type_.compile(dialect=sqlite.dialect())
        return f"{declared} CONSTRAINT {self.check.name} CHECK ({self.check.sql})"


def alter_sqlite_sync(sync_conn: Any, bp: Blueprint) -> None:
    """Alter a table in the order the PostgreSQL version does."""
    check_alter(sync_conn, bp)
    sync_conn.exec_driver_sql("PRAGMA defer_foreign_keys = ON")
    ops = operations(sync_conn)
    dropped_uniques, unique_indexes = dropped_unique_names(sync_conn, bp)
    for name in unique_indexes:
        ops.drop_index(name, table_name=bp.table)
    for name in bp.dropped_indexes:
        exists = sync_conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)
        ).scalar()
        ops.drop_index(name if exists else short_name(name), table_name=bp.table)
    dropped_keys = dropped_fk_names(sync_conn, bp)
    if _rebuilds_to_drop(bp) or dropped_uniques:
        with _rebuild(ops, sync_conn, bp, dropped=bp.dropped_columns) as (batch, _):
            for name in dropped_keys:
                batch.drop_constraint(name, type_="foreignkey")
            for name in dropped_uniques:
                batch.drop_constraint(name, type_="unique")
    for old, new in bp.renamed_columns:
        # Unlike a rebuild, this also updates checks, indexes, triggers and other tables' keys.
        ops.alter_column(bp.table, old, new_column_name=new)
    for col in bp.columns:
        if _adds_natively(col):
            new = sa_column(bp.table, col, "sqlite")
            if (check := col.sqlite_check()) is not None:
                new.type = _CheckedType(new.type, check)
            ops.add_column(bp.table, new, inline_references=True)
    if _rebuilds_to_add(bp):
        _add_by_rebuild(ops, sync_conn, bp)
    for uq in column_uniques(bp):
        ops.create_index(idx_name(bp.table, uq), bp.table, list(uq.columns), unique=True)
    create_indexes(ops, bp, "sqlite")


def _add_by_rebuild(ops: Operations, conn: Any, bp: Blueprint) -> None:
    existing = {c["name"]: c for c in sa.inspect(conn).get_columns(bp.table)}
    replaced = replaced_fk_names(conn, bp)
    with _rebuild(ops, conn, bp, adds=True) as (batch, stored):
        for name in replaced:
            batch.drop_constraint(name, type_="foreignkey")
        for col in bp.columns:
            computed = stored.c[col.name].computed if col.is_change else None
            if col.using is not None and (computed is not None or col.generated_expr):
                raise ValueError(f"change(using=...) can't fill {col.name!r}, which is generated.")
            if col.is_change and not col.generated_expr and computed is None:
                batch.alter_column(col.name, **alter_kwargs(existing[col.name], col, "sqlite"))
            elif not _adds_natively(col):
                new = sa_column(bp.table, col, "sqlite")
                if col.is_change:
                    batch.drop_column(col.name)
                if computed is not None and not col.generated_expr:
                    new = sa.Column(new.name, new.type, computed._copy(), nullable=new.nullable)
                batch.add_column(new)
        add_constraints(batch, bp, bp.uniques)
        added = [col for col in bp.columns if not _adds_natively(col)]
        for check in type_checks(
            col for col in added if not col.is_change or stored.c[col.name].computed is None
        ):
            batch.create_check_constraint(check_name(bp.table, check), sql_text(check.sql))
