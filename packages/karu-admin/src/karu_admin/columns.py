"""What the database says about a column, where the model doesn't."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import sqlalchemy as sa
from karu import db

from karu_admin.fields import plain_type
from karu_admin.forms import Input
from karu_admin.resources import Section

__all__ = ["single_lines"]


async def single_lines(section: Section, inputs: Iterable[Input]) -> set[str]:
    """Return the text fields that are asked for in one line.

    A column that the model gives a length is one. A plain ``Mapped[str]`` can be a long text in the
    database, so there the table decides.
    """
    single, unsure = set[str](), {}
    for item in inputs:
        if item.kind != "text":
            continue
        kind = plain_type(item.field.column)
        if isinstance(kind, sa.Text):
            continue
        if getattr(kind, "length", None):
            single.add(item.name)
        elif isinstance(column := sa.inspect(section.model).columns[item.name], sa.Column):
            unsure[item.name] = column
    if unsure:
        async with db.session(read_only=True) as session:
            long = await (await session.connection()).run_sync(_long, unsure.values())
        single |= {name for name, column in unsure.items() if column not in long}
    return single


def _long(connection: sa.Connection, columns: Iterable[sa.Column[str]]) -> list[sa.Column[str]]:
    inspector = sa.inspect(connection)
    found, tables = [], dict[sa.FromClause, dict[str, Any]]()
    for column in columns:
        if (table := column.table) not in tables:
            schema = getattr(table, "schema", None)
            reflected = inspector.get_columns(table.name, schema=schema)
            tables[table] = {one["name"]: one["type"] for one in reflected}
        if isinstance(tables[table].get(column.name), sa.Text):
            found.append(column)
    return found
