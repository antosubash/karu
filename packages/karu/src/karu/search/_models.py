"""The only place where ``karu.search`` reads model metadata and loads model rows."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

__all__ = [
    "find_record",
    "is_in_default_db",
    "is_model",
    "model_batches",
    "private_names",
    "record_key",
    "registered_class",
]


def _spec(model_cls: type[Any]) -> Any:
    return getattr(model_cls, "__karu_model_spec__", None)


def is_model(model_cls: type[Any]) -> bool:
    return _spec(model_cls) is not None


def private_names(model_cls: type[Any]) -> frozenset[str]:
    """Return the names of hidden and encrypted fields, and of their columns."""
    spec = _spec(model_cls)
    if spec is None:
        return frozenset()
    fields = spec.hidden_fields | spec.encrypted_fields
    return fields | {spec.field_to_column[name] for name in fields}


def registered_class(app: Any, record: Any) -> type[Any] | None:
    """Return the searchable model that ``record`` is an instance of, if one is registered.

    A subclass with a table of its own is another model, and counts only when it is registered.
    """
    spec = _spec(type(record))
    for cls in type(record).__mro__:
        if cls in app._searchable_models and is_model(cls) and _spec(cls).table == spec.table:
            return cls
    return None


def _records(app: Any, model_cls: type[Any]) -> Any:
    from karu.model import query

    return query(model_cls, db=app.db, encrypter=app.encrypter)


def record_key(record: Any) -> Any:
    """Return a record's primary key as JSON that keeps apart a ``UUID`` and its text."""
    key = getattr(record, _spec(type(record)).pk_field)
    return {"uuid": str(key)} if isinstance(key, UUID) else key


def is_in_default_db(app: Any, record: Any) -> bool:
    """Return whether ``find_record()`` looks in the database that ``record`` came from."""
    return getattr(record, "_karu_db_id", None) in (None, app.db.identity)


async def find_record(app: Any, model_cls: type[Any], key: Any) -> Any:
    """Return the current record for a ``record_key()``, or ``None``."""
    from karu.db import writer

    if isinstance(key, dict):
        key = UUID(key["uuid"])
    with writer(app.db):  # a replica may not have the write yet
        return await _records(app, model_cls).find(key)


async def model_batches(app: Any, model_cls: type[Any], size: int) -> AsyncIterator[list[Any]]:
    """Read all records that aren't soft-deleted, ``size`` at a time in key order."""
    key_field, key_column = _spec(model_cls).pk_field, _spec(model_cls).pk_column
    page = _records(app, model_cls).order_by(key_column).limit(size)
    batch = await page.get()
    while batch:
        yield batch
        if len(batch) < size:
            return
        batch = await page.where(key_column, ">", getattr(batch[-1], key_field)).get()
