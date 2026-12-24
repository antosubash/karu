"""The only place where ``karu.search`` reads model metadata and loads model rows."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from karu._internal.models import is_mapped

__all__ = [
    "database_of",
    "find_record",
    "is_model",
    "model_batches",
    "private_names",
    "record_key",
    "registered_classes",
]


def is_model(model_cls: type[Any]) -> bool:
    return is_mapped(model_cls)


def private_names(model_cls: type[Any]) -> frozenset[str]:
    """Return the names of hidden and encrypted fields, and of their columns."""
    if not is_mapped(model_cls):
        return frozenset()
    from karu.orm._output import hidden_names

    mapper: Any = model_cls.__mapper__
    names = hidden_names(mapper)
    return names | {mapper.columns[name].name for name in names if name in mapper.columns}


def registered_classes(app: Any, record: Any) -> list[type[Any]]:
    """Return the searchable models whose rows include ``record``'s.

    SQLAlchemy reads the rows of a subclass with those of its parents, so each registered one has
    the record in its index.
    """
    own = type(record)
    found = [cls for cls in own.__mro__ if cls in app._searchable_models and is_model(cls)]
    return [cls for cls in found if cls is own or not own.__mapper__.concrete]


def record_key(record: Any) -> Any:
    """Return a record's primary key as JSON that keeps apart a ``UUID`` and its text."""
    from karu.orm._records import key_of

    return key_of(record)


def database_of(app: Any, record: Any) -> Any:
    """Return the database that ``record`` came from."""
    from karu.orm import _records as rows

    return rows.database_of(record) or app.db


async def find_record(app: Any, db: Any, model_cls: type[Any], key: Any) -> Any:
    """Return the current record for a ``record_key()``, or ``None``."""
    from karu.db import writer
    from karu.orm._records import find_by_key

    with writer(db):  # a replica may not have the write yet
        return await find_by_key(db, model_cls, key)


async def model_batches(app: Any, model_cls: type[Any], size: int) -> AsyncIterator[list[Any]]:
    """Read all records that aren't soft-deleted, ``size`` at a time in key order."""
    from karu.orm._records import read_in_batches

    async for found in read_in_batches(app.db, model_cls, size):
        yield found
