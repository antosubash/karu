"""Reading and writing the rows of any model, for the parts of Karu that are given a class."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import lazyload, object_session, selectin_polymorphic, selectinload, undefer
from sqlalchemy.orm.attributes import set_committed_value

from karu._internal.scope import all_tenants
from karu.orm.types import stored
from karu.pagination.cursor import Cursor, InvalidCursorError

__all__ = [
    "database_of",
    "find_by",
    "find_by_key",
    "key_for",
    "key_of",
    "loaded_columns",
    "read_in_batches",
    "relation_loads",
    "save_changes",
    "update_column",
]


def database_of(record: object) -> Any:
    """Return the ``DB`` whose session an object is in, or ``None``."""
    session: Any = object_session(record)
    return None if session is None else session.scope.db


def key_of(record: Any) -> str:
    """Return a record's primary key as text that a queue can hold."""
    return key_for(type(record), type(record).__mapper__.primary_key_from_instance(record))


def key_for(model_cls: Any, identity: Any) -> str:
    """Return the values of a primary key as ``key_of()`` writes them."""
    key = zip(model_cls.__mapper__.primary_key, identity, strict=True)
    return Cursor(values=tuple(stored(column, value) for column, value in key)).encode()


async def find_by_key(db: Any, model_cls: type[Any], key: Any, *, load: Any = ()) -> Any:
    """Return the current record for a ``key_of()``, or ``None``. Deleted ones are left out."""
    try:
        parts = Cursor.decode(key).values
    except InvalidCursorError:  # as a job queued by an earlier version holds it
        parts = (key["uuid"] if isinstance(key, dict) else key,)
    columns, values = _compared(model_cls, parts)
    same = [column == value for column, value in zip(columns, values, strict=True)]
    async with db.session(read_only=True) as session:
        query = _whole(model_cls).options(*load).where(*same)
        return (await session.scalars(query)).unique().first()


async def find_by(db: Any, model_cls: type[Any], column: Any, values: list[Any]) -> list[Any]:
    """Return the records with one of the values in a column. Deleted ones are left out."""
    async with db.session(read_only=True) as session:
        found = await session.scalars(_whole(model_cls).where(column.in_(values)))
        return list(found.unique())


async def read_in_batches(
    db: Any, model_cls: Any, size: int, *, load: Any = ()
) -> AsyncIterator[list[Any]]:
    """Read all records that aren't deleted, ``size`` at a time in key order."""
    mapper = model_cls.__mapper__
    page = query = _whole(model_cls).options(*load).order_by(*mapper.primary_key).limit(size)
    while True:
        async with db.session(read_only=True) as session:
            batch = list((await session.scalars(page)).unique())
        if batch:
            yield batch
        if len(batch) < size:
            return
        columns, last = _compared(model_cls, mapper.primary_key_from_instance(batch[-1]))
        if len(columns) == 1:
            page = query.where(columns[0] > last[0])
        else:
            page = query.where(sa.tuple_(*columns) > sa.tuple_(*last))


def relation_loads(paths: tuple[tuple[Any, ...], ...]) -> list[Any]:
    """Return the query options that load each path of relationships with a record."""
    options = []
    for path in paths:
        option = selectinload(path[0].class_attribute)
        for relation in path[1:]:
            option = option.selectinload(relation.class_attribute)
        options.append(option)
    return options


def _whole(model_cls: Any) -> sa.Select[Any]:
    """Select a model with its deferred columns and its subclasses', to use after the session."""
    mapper = model_cls.__mapper__
    kinds = [kind for kind in mapper.self_and_descendants if not kind.concrete or kind is mapper]
    deferred = {
        attr: getattr(kind.class_, attr.key)
        for kind in kinds
        for attr in kind.column_attrs
        if attr.deferred
    }
    options = [undefer(column) for column in deferred.values()]
    if len(kinds) > 1:
        options.insert(0, selectin_polymorphic(model_cls, [kind.class_ for kind in kinds[1:]]))
    return sa.select(model_cls).options(*options)


def _compared(model_cls: Any, key: Any) -> tuple[Any, list[Any]]:
    columns = model_cls.__mapper__.primary_key
    return columns, [sa.literal(v, col.type) for col, v in zip(columns, key, strict=True)]


def loaded_columns(record: Any) -> dict[str, Any]:
    state = sa.inspect(record)
    names = [attr.key for attr in state.mapper.column_attrs]
    return {name: state.dict[name] for name in names if name in state.dict}


async def update_column(db: Any, record: Any, name: str, new: Any, *, old: Any = None) -> bool:
    """Write one column in one statement, if it is ``old`` when that is given.

    This sends no events and leaves ``updated_at`` alone. Other changes to ``record`` aren't saved.
    Return whether a row changed.
    """
    mapper = type(record).__mapper__
    column = mapper.columns[name]
    table = column.table  # a parent class may have it in a table of its own
    key = zip(table.primary_key, mapper.primary_key_from_instance(record), strict=True)
    kept = {col: col for col in table.c if col.onupdate is not None}
    query = sa.update(table).where(*(col == value for col, value in key))
    if old is not None:
        query = query.where(column == old)
    # The statement names the table, but only reaches the row of ``record``.
    with all_tenants():
        async with db.session() as session:
            result = await session.execute(query.values({**kept, column: new}))
    if not result.rowcount:
        return False
    set_committed_value(record, name, new)  # so a later save of the object doesn't write it again
    return True


async def save_changes(
    db: Any, record: Any, changes: Mapping[str, Any], *, unless_changed: str
) -> bool:
    """Save some of the values that were set on ``record``, with the model's events.

    Return ``False`` and save nothing if the row is gone, or now has another value than
    ``record`` in the field ``unless_changed``.
    """
    model_cls = type(record)
    key = tuple(model_cls.__mapper__.primary_key_from_instance(record))
    async with db.session() as session:
        # PostgreSQL refuses a lock in the queries that some relations load with, so the row
        # is locked without them, and then read again as the model loads it.
        # Only the model's own tables: those of subclasses that ``with_polymorphic`` joins are
        # on the nullable side of an outer join, which PostgreSQL can't lock either.
        tables = model_cls.__mapper__.tables
        locked = await session.get(
            model_cls, key, options=[lazyload("*")], with_for_update={"of": tables}
        )
        if locked is None:
            return False
        session.expunge(locked)
        stored = await session.get(model_cls, key)
        if stored is None or getattr(stored, unless_changed) != getattr(record, unless_changed):
            return False
        for name, value in changes.items():
            setattr(stored, name, value)
    for name, value in changes.items():
        set_committed_value(record, name, value)
    return True
