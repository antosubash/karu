"""Find what an earlier version of Karu left in a database that an app should repair."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

__all__ = ["find_problems"]


async def find_problems(db: Any) -> list[str]:
    """Describe each problem and its repair. Nothing is changed."""
    return await db._run_read(
        lambda conn: conn.run_sync(lambda sync: _misread_rules(sa.inspect(sync))),
        sql_hint="CHECK SCHEMA",
        force_writer=True,
        retry_safe=True,
    )


def _misread_rules(inspector: sa.Inspector) -> list[str]:
    """Find rules on one column that carry the name of another.

    Karu 0.2.1 and older read ``unique("a", "b")`` as a rule on ``a`` with the name ``b``.
    """
    found: list[str] = []
    for table in inspector.get_table_names():
        columns = {col["name"] for col in inspector.get_columns(table)}
        unique = inspector.get_unique_constraints(table)
        constraints = {rule["name"] for rule in unique}
        # PostgreSQL lists the index of a constraint too.
        indexes = [i for i in inspector.get_indexes(table) if i["name"] not in constraints]
        rules: list[tuple[str | None, list[Any], bool]] = [
            *((rule["name"], list(rule["column_names"]), True) for rule in unique),
            *((idx["name"], list(idx["column_names"]), bool(idx["unique"])) for idx in indexes),
        ]
        for name, on, is_unique in rules:
            if len(on) == 1 and name in columns - {*on}:
                kind = "unique" if is_unique else "index"
                found.append(
                    f"Table {table!r}: the {kind} rule {name!r} covers only {on[0]!r}. If the "
                    f'migration says {kind}("{on[0]}", "{name}"), Karu 0.2.1 made the wrong rule. '
                    f'Repair it in a new migration with drop_{kind}("{name}") and '
                    f'{kind}("{on[0]}", "{name}"). The guide "Database and Migrations" shows how.'
                )
    return found
