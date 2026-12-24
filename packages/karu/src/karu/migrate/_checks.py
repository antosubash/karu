"""Find what an earlier version of Karu left in a database that an app should repair."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from karu.schema._sqlite_sql import unique_constraints

__all__ = ["find_problems"]


async def find_problems(db: Any) -> list[str]:
    """Describe each problem and its repair. Nothing is changed."""
    return await db._run_read(
        lambda conn: conn.run_sync(_misread_rules),
        sql_hint="CHECK SCHEMA",
        force_writer=True,
        retry_safe=True,
    )


def _misread_rules(conn: Any) -> list[str]:
    """Find rules on one column that carry the name of another.

    Karu 0.2.1 and older read ``unique("a", "b")`` as a rule on ``a`` with the name ``b``.
    """
    inspector = sa.inspect(conn)
    found: list[str] = []
    for table in inspector.get_table_names():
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
                    f"migration says {meant}, Karu 0.2.1 made the wrong rule. Repair it in a new "
                    f'migration with drop_{kind}("{name}") and {meant}, and add every other rule '
                    f"that your migrations start with {on[0]!r}: the database may have merged them "
                    'into this one. The guide "Database and Migrations" shows how.'
                )
    return found
