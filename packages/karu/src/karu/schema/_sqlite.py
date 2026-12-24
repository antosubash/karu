"""SQLite table changes: its own ALTER TABLE where that works, a rebuild where it doesn't."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Generator, Sequence
from typing import Any, NamedTuple

import sqlalchemy as sa
from alembic.operations import BatchOperations, Operations
from sqlalchemy.exc import OperationalError

from karu.db.errors import DialectCapabilityError
from karu.schema.blueprint import Blueprint
from karu.schema.columns import ColumnDef, escape_colons, sql_text
from karu.schema.ops import (
    add_constraints,
    alter_kwargs,
    check_alter,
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
    return bool(bp.dropped_columns or bp.dropped_foreigns or bp.dropped_uniques)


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


def sqlite_foreign_key_violations(conn: Any) -> list[str]:
    """Return a "child -> parent" line for each row whose parent is missing."""
    found: list[str] = []
    for table in sa.inspect(conn).get_table_names():
        try:
            broken = conn.exec_driver_sql(f"PRAGMA foreign_key_check({_quote(table)})").fetchall()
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
    for row in conn.exec_driver_sql(f"PRAGMA foreign_key_list({_quote(table)})").mappings():
        before = keys[row["id"]].columns if row["id"] in keys else ()
        actions = (None if row[a] == "NO ACTION" else row[a] for a in ("on_delete", "on_update"))
        keys[row["id"]] = _StoredKey((*before, row["from"]), *actions)
    return keys


def _quote(name: str) -> str:
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


#: Text and comments, in which words mean nothing.
_TEXT = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*[\s\S]*?\*/")


#: Keywords of expressions and indexes. SQLite refuses most of them as column names.
_KEYWORDS = frozenset(
    {
        "and",
        "as",
        "asc",
        "between",
        "case",
        "collate",
        "desc",
        "else",
        "end",
        "escape",
        "glob",
        "in",
        "is",
        "isnull",
        "like",
        "not",
        "notnull",
        "null",
        "or",
        "then",
        "when",
        "where",
    }
)
_QUOTED = re.compile(r'"((?:[^"]|"")+)"|`([^`]+)`|\[([^\]]+)\]')
_TOKEN = re.compile(rf"{_QUOTED.pattern}|{_TEXT.pattern}")
_COLUMN = re.compile(rf"{_QUOTED.pattern}|(\w+)(?!\w)(?!\s*\()")


def _columns_in(sql: str) -> set[str]:
    """Return the names in ``sql`` that can be columns, in lower case."""
    found: set[str] = set()
    for *quoted, bare in _COLUMN.findall(_TEXT.sub(" ", sql)):
        found.add("".join(quoted).replace('""', '"').lower())
        if bare.lower() not in _KEYWORDS:
            found.add(bare.lower())
    return found


def _has_keyword(sql: str, keyword: str) -> bool:
    bare = _QUOTED.sub(" ", _TEXT.sub(" ", sql))
    return re.search(rf"\b{keyword}\b", bare, re.IGNORECASE) is not None


def _to_closing_parenthesis(sql: str) -> str:
    """Cut ``sql`` where a parenthesis closes that it didn't open."""
    depth = 0
    for match in re.finditer(rf"{_TEXT.pattern}|[()]", sql):
        depth += {"(": 1, ")": -1}.get(match[0], 0)
        if depth < 0:
            return sql[: match.start()]
    return sql


def _definitions(sql: str) -> Generator[str]:
    """Split the SQL of a table into its columns and constraints, without comments."""
    sql = _TOKEN.sub(lambda m: " " if m[0].startswith(("--", "/*")) else m[0], sql)
    depth = start = 0
    for match in re.finditer(rf"{_TOKEN.pattern}|[(),]", sql):
        depth += {"(": 1, ")": -1}.get(match[0], 0)
        if match[0] == "(" and depth == 1:
            start = match.end()
        elif (match[0] == "," and depth == 1) or (match[0] == ")" and depth == 0):
            yield sql[start : match.start()]
            start = match.end()


_DEFINED_NAME = re.compile(rf"\s*({_TOKEN.pattern}|[\w$]+)")


def _unquoted(name: str) -> str:
    quote = name[0]
    if quote in "\"'`":
        return name[1:-1].replace(quote * 2, quote)
    return name[1:-1] if quote == "[" else name


def _generated_expression(sql: str, column: str) -> str:
    """Return the expression of a generated column. SQLAlchemy confuses similar names."""
    for definition in _definitions(sql):
        name = _DEFINED_NAME.match(definition)
        if name and _unquoted(name[1]).lower() == column.lower():
            for match in re.finditer(rf"{_TOKEN.pattern}|\bas\s*\(", definition, re.IGNORECASE):
                if match[0].endswith("(") and match[0][:2].lower() == "as":
                    return _to_closing_parenthesis(definition[match.end() :])
    raise DialectCapabilityError(f"Cannot read the expression of generated column {column!r}.")


def _reflect(conn: Any, table: str, dropped: set[str]) -> sa.Table:
    """Reflect a table for a rebuild, and correct what SQLAlchemy leaves out or misreads.

    Constraints that use a ``dropped`` column are left out, as PostgreSQL drops them too.
    """
    sql = conn.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).scalar()
    if _has_keyword(sql or "", "collate"):
        raise DialectCapabilityError(
            f"Cannot rebuild SQLite table {table!r}: it has a COLLATE clause, which would be "
            "lost. Recreate the table with raw SQL instead."
        )
    info = conn.exec_driver_sql(f"PRAGMA table_xinfo({_quote(table)})").mappings()
    stored = {row["name"]: row["hidden"] == 3 for row in info}

    def fix_column(_inspector: Any, _table: Any, column: Any) -> None:
        # SQLAlchemy reads ":name" in a default as a parameter.
        if isinstance(column.get("default"), str):
            column["default"] = escape_colons(column["default"])
        if computed := column.get("computed"):
            computed["sqltext"] = sql_text(_generated_expression(sql or "", column["name"]))
            computed["persisted"] = stored[column["name"]]

    found = sa.Table(
        table,
        sa.MetaData(),
        autoload_with=conn,
        resolve_fks=False,
        listeners=[("column_reflect", fix_column)],
        sqlite_autoincrement=_has_keyword(sql or "", "autoincrement"),
    )
    for const in list(found.constraints):
        used = {col.name.lower() for col in getattr(const, "columns", ())}
        if isinstance(const, sa.CheckConstraint) or used & dropped:
            found.constraints.remove(const)
    for chk in sa.inspect(conn).get_check_constraints(table):
        if not _columns_in(chk["sqltext"]) & dropped:
            check = sa.CheckConstraint(sql_text(chk["sqltext"]), name=chk["name"])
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
        columns = _columns_in(sql.partition("(")[2]) if kind == "index" else set()
        if not columns & dropped:
            replay.append(sql)
        conn.exec_driver_sql(f"DROP {kind} {_quote(name)}")
    return replay


@contextlib.contextmanager
def _rebuild(
    ops: Operations, conn: Any, bp: Blueprint, *, dropped: Sequence[str] = ()
) -> Generator[tuple[BatchOperations, sa.Table]]:
    """Recreate a table through Alembic, and drop the ``dropped`` columns from it.

    The new table has them without constraints, so that SQLite can drop them itself. It refuses
    to when a view, a trigger or a generated column uses one. Yields the table as it was, too.
    """
    table, gone = bp.table, {name.lower() for name in dropped}
    replay = _take_indexes_and_triggers(conn, table, gone)
    current = _reflect(conn, table, gone)
    # Views and other tables' triggers name this table while it is briefly missing.
    conn.exec_driver_sql("PRAGMA legacy_alter_table = ON")
    try:
        with ops.batch_alter_table(table, recreate="always", copy_from=current) as batch:
            changed = {col.name for col in bp.columns if col.is_change}
            for col in current.columns:
                # SQLite refuses to copy values into generated columns, so add those again.
                if col.computed is not None and col.name not in {*dropped, *changed}:
                    batch.drop_column(col.name)
                    batch.add_column(col._copy())
            for name in dropped:
                batch.drop_column(name)
                batch.add_column(sa.Column(name, sa.Integer()))
            yield batch, current
    finally:
        conn.exec_driver_sql("PRAGMA legacy_alter_table = OFF")
    for sql in replay:
        conn.exec_driver_sql(sql)
    for name in dropped:
        ops.drop_column(table, name)


def alter_sqlite_sync(sync_conn: Any, bp: Blueprint) -> None:
    """Alter a table in the order the PostgreSQL version does."""
    check_alter(sync_conn, bp)
    sync_conn.exec_driver_sql("PRAGMA defer_foreign_keys = ON")
    ops = operations(sync_conn)
    unique_constraints, unique_indexes = dropped_unique_names(sync_conn, bp)
    for name in unique_indexes:
        ops.drop_index(name, table_name=bp.table)
    for name in bp.dropped_indexes:
        exists = sync_conn.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)
        ).scalar()
        ops.drop_index(name if exists else short_name(name), table_name=bp.table)
    dropped_keys = dropped_fk_names(sync_conn, bp)
    if _rebuilds_to_drop(bp):
        with _rebuild(ops, sync_conn, bp, dropped=bp.dropped_columns) as (batch, _):
            for name in dropped_keys:
                batch.drop_constraint(name, type_="foreignkey")
            for name in unique_constraints:
                batch.drop_constraint(name, type_="unique")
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
    with _rebuild(ops, conn, bp) as (batch, stored):
        for name in replaced:
            batch.drop_constraint(name, type_="foreignkey")
        for col in bp.columns:
            computed = stored.c[col.name].computed if col.is_change else None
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
