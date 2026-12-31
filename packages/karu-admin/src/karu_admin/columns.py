"""What the database says about a column, where the model doesn't."""

from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa
from karu import db, services_of

from karu_admin.fields import plain_type
from karu_admin.forms import Input
from karu_admin.resources import Section
from karu_admin.settings import Settings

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
        cache = services_of(Settings)._long_columns
        missing = [
            col
            for col in unsure.values()
            if (getattr(col.table, "schema", None), col.table.name) not in cache
        ]
        if missing:
            async with db.session(read_only=True) as session:
                reflected = await (await session.connection()).run_sync(_long_by_table, missing)
            cache.update(reflected)
        single |= {
            name
            for name, col in unsure.items()
            if col.name not in cache.get((getattr(col.table, "schema", None), col.table.name), ())
        }
    return single


def _long_by_table(
    connection: sa.Connection, columns: Iterable[sa.Column[str]]
) -> dict[tuple[str | None, str], frozenset[str]]:
    inspector = sa.inspect(connection)
    found: dict[tuple[str | None, str], frozenset[str]] = {}
    for column in columns:
        table = column.table
        schema = getattr(table, "schema", None)
        key = (schema, table.name)
        if key not in found:
            reflected = inspector.get_columns(table.name, schema=schema)
            found[key] = frozenset(
                one["name"] for one in reflected if isinstance(one["type"], sa.Text)
            )
    return found
