"""The only place where ``karu.search`` reads model metadata and loads model rows."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

from karu._internal.models import is_mapped

__all__ = [
    "find_record",
    "is_in_default_db",
    "is_model",
    "is_trashed",
    "model_batches",
    "private_names",
    "record_key",
    "registered_class",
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


def registered_class(app: Any, record: Any) -> type[Any] | None:
    """Return the searchable model that ``record`` is an instance of, if one is registered.

    A ``karu.model`` subclass with a table of its own is another model, and counts only when it is
    registered.
    """
    own = type(record)
    for cls in own.__mro__:
        if cls not in app._searchable_models or not is_model(cls):
            continue
        # SQLAlchemy reads the rows of a subclass with the parent's, unless they have no table
        # in common.
        if is_mapped(own):
            same = not own.__mapper__.concrete or cls is own
        else:
            same = _spec(cls).table == _spec(own).table
        if same:
            return cls
    return None


def _records(app: Any, model_cls: type[Any]) -> Any:
    from karu.model import query

    return query(model_cls, db=app.db, encrypter=app.encrypter)


def record_key(record: Any) -> Any:
    """Return a record's primary key as JSON that keeps apart a ``UUID`` and its text."""
    if is_mapped(type(record)):
        parts = [
            _as_json(part) for part in type(record).__mapper__.primary_key_from_instance(record)
        ]
        return parts[0] if len(parts) == 1 else parts
    return _as_json(getattr(record, _spec(type(record)).pk_field))


def _as_json(key: Any) -> Any:
    return {"uuid": str(key)} if isinstance(key, UUID) else key


def _from_json(key: Any) -> Any:
    if isinstance(key, list):
        return tuple(_from_json(part) for part in key)
    return UUID(key["uuid"]) if isinstance(key, dict) else key


def is_in_default_db(app: Any, record: Any) -> bool:
    """Return whether ``find_record()`` looks in the database that ``record`` came from."""
    if is_mapped(type(record)):
        from karu.orm.session import database_of

        db = database_of(record)
        return db is None or db.identity == app.db.identity
    return getattr(record, "_karu_db_id", None) in (None, app.db.identity)


def is_trashed(record: Any) -> bool:
    """Return whether a SQLAlchemy model is soft-deleted, so an update must not index it again."""
    if not is_mapped(type(record)):
        return False
    from karu.orm import SoftDeletes

    return isinstance(record, SoftDeletes) and record.deleted_at is not None


async def find_record(app: Any, model_cls: type[Any], key: Any) -> Any:
    """Return the current record for a ``record_key()``, or ``None``."""
    from karu.db import writer

    key = _from_json(key)
    with writer(app.db):  # a replica may not have the write yet
        if is_mapped(model_cls):
            async with app.db.session(read_only=True) as session:
                return await session.get(model_cls, key)
        return await _records(app, model_cls).find(key)


async def model_batches(app: Any, model_cls: type[Any], size: int) -> AsyncIterator[list[Any]]:
    """Read all records that aren't soft-deleted, ``size`` at a time in key order."""
    if is_mapped(model_cls):
        async for found in _mapped_batches(app, model_cls, size):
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


async def _mapped_batches(app: Any, model_cls: type[Any], size: int) -> AsyncIterator[list[Any]]:
    import sqlalchemy as sa

    from karu import orm

    mapper: Any = model_cls.__mapper__
    key = getattr(model_cls, mapper.get_property_by_column(mapper.primary_key[0]).key)
    cursor: str | None = None
    while True:
        async with app.db.session(read_only=True) as session:
            page = await orm.cursor_paginate(
                session, sa.select(model_cls), order_by=key, cursor=cursor, per_page=size
            )
        if page.items:
            yield list(page.items)
        if page.next_cursor is None:
            return
        cursor = page.next_cursor
