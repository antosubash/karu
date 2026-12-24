"""Reading whole rows by their primary key, for code that keeps a copy of them elsewhere."""

from __future__ import annotations

from collections.abc import AsyncIterator
from enum import Enum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import object_session, undefer

from karu.pagination.cursor import Cursor

__all__ = ["database_of", "find_by_key", "key_of", "read_in_batches"]


def database_of(record: object) -> Any:
    """Return the ``DB`` whose session an object is in, or ``None``."""
    session: Any = object_session(record)
    return None if session is None else session.scope.db


def key_of(record: Any) -> str:
    """Return a record's primary key as text that a queue can hold."""
    key = type(record).__mapper__.primary_key_from_instance(record)
    # SQLAlchemy's Enum takes a member's name too.
    return Cursor(values=tuple(v.name if isinstance(v, Enum) else v for v in key)).encode()


async def find_by_key(db: Any, model_cls: type[Any], key: str) -> Any:
    """Return the current record for a ``key_of()``, or ``None``. Deleted ones are left out."""
    columns, values = _compared(model_cls, Cursor.decode(key).values)
    same = [column == value for column, value in zip(columns, values, strict=True)]
    async with db.session(read_only=True) as session:
        return (await session.scalars(_whole(model_cls).where(*same))).unique().first()


async def read_in_batches(db: Any, model_cls: Any, size: int) -> AsyncIterator[list[Any]]:
    """Read all records that aren't deleted, ``size`` at a time in key order."""
    mapper = model_cls.__mapper__
    page = query = _whole(model_cls).order_by(*mapper.primary_key).limit(size)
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


def _whole(model_cls: Any) -> sa.Select[Any]:
    """Select a model with its deferred columns, which can't be loaded later."""
    deferred = [attr.key for attr in model_cls.__mapper__.column_attrs if attr.deferred]
    return sa.select(model_cls).options(*(undefer(getattr(model_cls, key)) for key in deferred))


def _compared(model_cls: Any, key: Any) -> tuple[Any, list[Any]]:
    columns = model_cls.__mapper__.primary_key
    return columns, [sa.literal(v, col.type) for col, v in zip(columns, key, strict=True)]
