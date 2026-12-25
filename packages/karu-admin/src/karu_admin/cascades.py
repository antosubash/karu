"""What else goes when a record is deleted, to say so before someone does it.

The models say what their relationships take along, and the database what its foreign keys do,
which the models don't have to know about. Keys from other schemas than the records' aren't seen.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import batched
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ONETOMANY, Mapper, Session

__all__ = ["MOST", "Lost", "also_deleted"]

MOST = 1000
"""The most rows of one table that are counted through the database's keys."""

_AT_ONCE = 500
"""How many keys go into one query: a database takes only so many values."""


@dataclass(frozen=True, slots=True)
class Lost:
    """Rows of one table that would be deleted along with a record."""

    table: str
    rows: int
    """One more than ``MOST`` stands for any number above it."""


type _Name = tuple[str | None, str]
type _Edge = tuple[_Name, tuple[str, ...], _Name, tuple[str, ...]]
"""The table and columns that are referred to, and those that refer to them."""


async def also_deleted(session: AsyncSession, record: object) -> list[Lost]:
    """Count the rows that would be deleted with ``record``, not counting itself.

    It loads what the relationships cascade to, as deleting the record would.
    """
    return await session.run_sync(_count, record)


def _count(session: Session, record: object) -> list[Lost]:
    state = sa.inspect(record)
    # The same walk that session.delete() takes.
    walk = state.mapper.cascade_iterator("delete", state)
    along = [item for item, *_ in walk if item is not record]  # a cascade can lead back
    gone = [record, *along]
    mappers = [sa.inspect(type(item)) for item in gone]
    connection = session.connection()
    keys, edges = _schema(connection, {t.schema for m in mappers for t in m.tables})

    counts: dict[_Name, int] = {}
    for item in along:
        table = sa.inspect(type(item)).local_table
        name = (table.schema, table.name)
        counts[name] = counts.get(name, 0) + 1

    # The rows that the app deletes itself, as the database has them.
    found: dict[_Name, set[tuple[Any, ...]]] = {}
    waiting: list[tuple[_Name, list[dict[str, Any]], bool]] = []
    tables: dict[sa.Table, tuple[list[sa.Column[Any]], list[tuple[Any, ...]]]] = {}
    for item, mapper in zip(gone, mappers, strict=True):
        for table in mapper.tables:
            # A table without a key of its own can have one that the model names.
            columns = list(table.primary_key) or [c for c in mapper.primary_key if c.table is table]
            if columns:
                value = tuple(getattr(item, mapper.get_property_by_column(c).key) for c in columns)
                tables.setdefault(table, (columns, []))[1].append(value)
    for table, (columns, ids) in tables.items():
        name = (table.schema, table.name)
        query = sa.select(sa.text("*")).select_from(table)
        rows = [
            dict(row)
            for some in batched(ids, _AT_ONCE)
            for row in connection.execute(query.where(sa.tuple_(*columns).in_(some))).mappings()
        ]
        found[name] = {tuple(row[c] for c in keys.get(name, ())) for row in rows}
        waiting.append((name, rows, True))

    # A relationship without a delete cascade empties the key before the database can follow it.
    emptied = _emptied(mappers)
    while waiting:
        parent, rows, by_app = waiting.pop()
        for edge in edges:
            referred, columns, child, referring = edge
            if referred != parent or (by_app and edge in emptied):
                continue
            wanted = [tuple(row.get(c) for c in columns) for row in rows]
            wanted = [value for value in wanted if None not in value]
            if not wanted:
                continue
            query = sa.select(sa.text("*")).select_from(sa.table(child[1], schema=child[0]))
            matches = sa.tuple_(*map(sa.column, referring))
            new = []
            for some in batched(wanted, _AT_ONCE):
                batch = query.where(matches.in_(some)).limit(MOST + 1)
                for row in connection.execute(batch).mappings():
                    if primary := keys.get(child):  # without one, rows can't be told apart
                        key = tuple(row[c] for c in primary)
                        if key in found.setdefault(child, set()):
                            continue
                        found[child].add(key)
                    new.append(dict(row))
                if len(new) > MOST:
                    break
            if new:
                counts[child] = min(counts.get(child, 0) + len(new), MOST + 1)
                if counts[child] <= MOST:  # or else it is "more than" already
                    waiting.append((child, new, False))
    return [Lost(name[1], rows) for name, rows in counts.items()]


def _emptied(mappers: Iterable[Mapper[Any]]) -> set[_Edge]:
    """Return the keys that the app sets to NULL when it deletes records of these models."""
    edges: set[_Edge] = set()
    for relation in (r for mapper in mappers for r in mapper.relationships):
        if relation.direction is not ONETOMANY or relation.cascade.delete:
            continue
        if relation.viewonly or relation.passive_deletes:
            continue
        here, there = zip(*relation.local_remote_pairs, strict=True)
        edges.add(
            (
                (here[0].table.schema, here[0].table.name),
                tuple(column.name for column in here),
                (there[0].table.schema, there[0].table.name),
                tuple(column.name for column in there),
            )
        )
    return edges


def _schema(
    connection: sa.Connection, schemas: set[str | None]
) -> tuple[dict[_Name, tuple[str, ...]], list[_Edge]]:
    """Return the primary key of each table, and the foreign keys that cascade."""
    inspector = sa.inspect(connection)
    keys: dict[_Name, tuple[str, ...]] = {}
    edges: list[_Edge] = []
    for schema in schemas:
        for name, key in inspector.get_multi_pk_constraint(schema=schema).items():
            keys[name] = tuple(key["constrained_columns"])
        if connection.dialect.name == "sqlite":
            edges += _sqlite_cascades(connection, inspector, schema, keys)
            continue
        # A partition repeats the keys of its table, which already covers its rows.
        partitions = set(
            connection.scalars(sa.text("SELECT relname FROM pg_class WHERE relispartition"))
        )
        for name, foreign in inspector.get_multi_foreign_keys(schema=schema).items():
            edges += [
                (
                    (one["referred_schema"] or schema, one["referred_table"]),
                    tuple(one["referred_columns"]),
                    name,
                    tuple(one["constrained_columns"]),
                )
                for one in foreign
                if name[1] not in partitions
                and str(one.get("options", {}).get("ondelete", "")).upper() == "CASCADE"
            ]
    return keys, edges


def _sqlite_cascades(
    connection: sa.Connection,
    inspector: sa.Inspector,
    schema: str | None,
    keys: dict[_Name, tuple[str, ...]],
) -> list[_Edge]:
    """Ask SQLite itself: SQLAlchemy doesn't see ``ON DELETE`` on a key that a column declares."""
    quote = connection.dialect.identifier_preparer.quote_identifier
    prefix = f"{quote(schema)}." if schema else ""
    edges: list[_Edge] = []
    for table in inspector.get_table_names(schema=schema):
        statement = f"PRAGMA {prefix}foreign_key_list({quote(table)})"
        parts: dict[int, list[Any]] = {}
        for row in connection.exec_driver_sql(statement).mappings():
            if row["on_delete"].upper() == "CASCADE":
                parts.setdefault(row["id"], []).append(row)
        for rows in parts.values():
            rows.sort(key=lambda row: row["seq"])
            referred = (schema, rows[0]["table"])
            # A key that names no columns refers to the primary key.
            columns = tuple(row["to"] for row in rows)
            if None in columns:
                columns = keys.get(referred, ())
            edges.append((referred, columns, (schema, table), tuple(row["from"] for row in rows)))
    return edges
