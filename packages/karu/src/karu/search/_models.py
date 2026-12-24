"""The only place where ``karu.search`` reads model metadata and loads model rows."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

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


def _spec(model_cls: type[Any]) -> Any:
    return getattr(model_cls, "__karu_model_spec__", None)


def is_model(model_cls: type[Any]) -> bool:
    return _spec(model_cls) is not None or is_mapped(model_cls)


def private_names(model_cls: type[Any]) -> frozenset[str]:
    """Return the names of hidden and encrypted fields, and of their columns."""
    if is_mapped(model_cls):
        from karu.orm._output import hidden_names

        mapper: Any = model_cls.__mapper__
        names = hidden_names(mapper)
        return names | {mapper.columns[name].name for name in names if name in mapper.columns}
    spec = _spec(model_cls)
    if spec is None:
        return frozenset()
    fields = spec.hidden_fields | spec.encrypted_fields
    return fields | {spec.field_to_column[name] for name in fields}


def registered_classes(app: Any, record: Any) -> list[type[Any]]:
    """Return the searchable models whose rows include ``record``'s.

    SQLAlchemy reads the rows of a subclass with those of its parents, so each registered one has
    the record in its index. A ``karu.model`` class is another model if its table is another one.
    """
    own = type(record)
    found = [cls for cls in own.__mro__ if cls in app._searchable_models and is_model(cls)]
    if is_mapped(own):
        return [cls for cls in found if cls is own or not own.__mapper__.concrete]
    return [cls for cls in found if _spec(cls).table == _spec(own).table][:1]


def _records(app: Any, model_cls: type[Any]) -> Any:
    from karu.model import query

    return query(model_cls, db=app.db, encrypter=app.encrypter)


def record_key(record: Any) -> Any:
    """Return a record's primary key as JSON that keeps apart a ``UUID`` and its text."""
    if is_mapped(type(record)):
        from karu.orm._records import key_of

        return key_of(record)
    key = getattr(record, _spec(type(record)).pk_field)
    return {"uuid": str(key)} if isinstance(key, UUID) else key


def database_of(app: Any, record: Any) -> Any:
    """Return the database that ``record`` came from, or ``None`` if only its identity is known."""
    if is_mapped(type(record)):
        from karu.orm import _records as rows

        return rows.database_of(record) or app.db
    known = getattr(record, "_karu_db_id", None) in (None, app.db.identity)
    return app.db if known else None


async def find_record(app: Any, db: Any, model_cls: type[Any], key: Any) -> Any:
    """Return the current record for a ``record_key()``, or ``None``."""
    from karu.db import writer

    with writer(db):  # a replica may not have the write yet
        if is_mapped(model_cls):
            from karu.orm._records import find_by_key

            return await find_by_key(db, model_cls, key)
        if isinstance(key, dict):
            key = UUID(key["uuid"])
        return await _records(app, model_cls).find(key)


async def model_batches(app: Any, model_cls: type[Any], size: int) -> AsyncIterator[list[Any]]:
    """Read all records that aren't soft-deleted, ``size`` at a time in key order."""
    if is_mapped(model_cls):
        from karu.orm._records import read_in_batches

        async for found in read_in_batches(app.db, model_cls, size):
            yield found
        return
    key_field, key_column = _spec(model_cls).pk_field, _spec(model_cls).pk_column
    page = _records(app, model_cls).order_by(key_column).limit(size)
    batch = await page.get()
    while batch:
        yield batch
        if len(batch) < size:
            return
        batch = await page.where(key_column, ">", getattr(batch[-1], key_field)).get()
