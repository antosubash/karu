"""Find what an earlier version of Karu left in a database that an app should repair."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import NoSuchTableError

from karu.schema._sqlite_sql import quote, unique_constraints
from karu.schema.columns import ColumnDef

__all__ = ["find_problems"]


async def find_problems(db: Any) -> list[str]:
    """Describe each problem and its repair. Nothing is changed."""
    return await db._run_read(
        lambda conn: conn.run_sync(_problems),
        sql_hint="CHECK SCHEMA",
        force_writer=True,
        retry_safe=True,
    )


def _problems(conn: Any) -> list[str]:
    checks: list[Callable[[Any, sa.Inspector, str], list[str]]] = [_misread_rules, _slow_queue]
    if conn.dialect.name == "sqlite":
        checks.append(_invalid_values)
    inspector = sa.inspect(conn)
    found: list[str] = []
    for table in inspector.get_table_names():
        with contextlib.suppress(NoSuchTableError):  # another program dropped it meanwhile
            found += [problem for check in checks for problem in check(conn, inspector, table)]
    return found


def _misread_rules(conn: Any, inspector: sa.Inspector, table: str) -> list[str]:
    """Find rules on one column that carry the name of another.

    Early versions of Karu read ``unique("a", "b")`` as a rule on ``a`` with the name ``b``.
    """
    found: list[str] = []
    columns = {col["name"] for col in inspector.get_columns(table)}
    rules = [
        ("unique", rule["name"], rule["column_names"], "")
        for rule in unique_constraints(conn, table)
    ]
    constraints = {name for _, name, _, _ in rules}
    for idx in inspector.get_indexes(table):
        if idx["name"] not in constraints:  # PostgreSQL lists the index of a constraint too
            where = idx.get("dialect_options", {}).get(f"{conn.dialect.name}_where")
            options = ", unique=True" if idx["unique"] else ""
            options += f", where={str(where)!r}" if where is not None else ""
            rules.append(("index", idx["name"], idx["column_names"], options))
    for kind, name, on, options in rules:
        if len(on) == 1 and name in columns - {*on}:
            meant = f'{kind}("{on[0]}", "{name}"{options})'
            found.append(
                f"Table {table!r}: the {kind} rule {name!r} covers only {on[0]!r}. If the "
                f"migration says {meant}, an earlier Karu made it wrongly. Repair it in a new "
                f'migration with drop_{kind}("{name}") and {meant}, and add every other rule '
                f"that your migrations start with {on[0]!r}: the database may have merged them "
                'into this one. The guide "Database and Migrations" shows how.'
            )
    return found


def _slow_queue(_conn: Any, inspector: sa.Inspector, table: str) -> list[str]:
    """Find the jobs table of an earlier Karu, whose index doesn't keep a long queue fast."""
    if f"{table}_ready_idx" not in {idx["name"] for idx in inspector.get_indexes(table)}:
        return []
    if not {"queue", "reserved_at", "available_at"} <= {
        col["name"] for col in inspector.get_columns(table)
    }:
        return []
    if table == "jobs":
        call = "create_queue_tables(schema)"
    else:
        call = (
            f"create_queue_tables(schema, jobs_table={table!r}, ...), with the same table names as "
            "the first time,"
        )
    return [
        f"Table {table!r}: its indexes are from Karu 0.0.8 or older, and the queue slows down when "
        f"many jobs wait. Add a migration that calls {call} from karu.queue again. It keeps the "
        "jobs and only changes the indexes."
    ]


def _invalid_values(conn: Any, inspector: sa.Inspector, table: str) -> list[str]:
    """Count the values that SQLite took although they don't fit the type of their column.

    Columns that this version of Karu made have a rule that refuses them.
    """
    checked = {check["name"] for check in inspector.get_check_constraints(table)}
    rules = {
        col["name"]: (column, check)
        for col in inspector.get_columns(table)
        if (column := _column(col)) is not None
        and (check := column.sqlite_check()) is not None
        and check.name not in checked
    }
    if not rules:
        return []
    counts = conn.exec_driver_sql(
        f"SELECT {', '.join(f'total(NOT ({check.sql}))' for _, check in rules.values())} "  # noqa: S608
        f"FROM {quote(table)}"
    ).one()
    found: list[str] = []
    for (name, (column, _)), count in zip(rules.items(), counts, strict=True):
        if count:
            kind = f"decimal({column.precision}, {column.scale})"
            kind = kind if column.kind == "decimal" else column.kind
            found.append(
                f"Table {table!r}: {int(count)} value(s) of {name!r} are not a valid {kind}. "
                "An earlier version of Karu stored such values without an error. The guide "
                '"Database and Migrations" shows how to find and correct them.'
            )
    return found


def _column(reflected: Any) -> ColumnDef | None:
    """Return the column that ``Blueprint`` would declare with the same type, if it has a rule."""
    kind, name = reflected["type"], reflected["name"]
    if reflected.get("computed") or not name.isidentifier():
        return None
    if isinstance(kind, sa.Boolean):
        return ColumnDef(name, "boolean")
    if isinstance(kind, sa.Integer):
        return ColumnDef(name, "integer")
    if isinstance(kind, sa.Float):
        return ColumnDef(name, "float")
    if isinstance(kind, sa.Numeric) and kind.precision is not None and kind.scale is not None:
        return ColumnDef(name, "decimal", precision=kind.precision, scale=kind.scale)
    return None
