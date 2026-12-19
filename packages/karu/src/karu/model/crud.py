"""Static CRUD fast paths, soft deletes, route binding, and writer-read refresh."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import Any

from karu._internal.errors import NotFoundError
from karu.date import now as date_now
from karu.db import DB
from karu.db import current as current_db
from karu.model._crud_bulk import (
    first_or_create,
    insert_many,
    update_or_create,
    update_or_insert,
    upsert,
)
from karu.model.events import (
    Created,
    Creating,
    Deleted,
    Deleting,
    Restored,
    Restoring,
    Saved,
    Saving,
    Updated,
    Updating,
    fire_hook,
)
from karu.model.hydrate import dehydrate_insert, dehydrate_update, hydrate_row
from karu.model.meta import (
    ModelSpec,
    _find_route_key_field,
    _init_model_slots,
    _supports_internal_slot,
    is_same,
    model_spec,
)
from karu.str.case import snake

__all__ = [
    "create",
    "delete",
    "find",
    "find_or_fail",
    "first_or_create",
    "fresh",
    "from_route",
    "insert_many",
    "is_same",
    "refresh",
    "replicate",
    "restore",
    "save",
    "update",
    "update_or_create",
    "update_or_insert",
    "upsert",
]


def _resolve_db(explicit: DB | None = None) -> DB:
    return explicit if explicit is not None else current_db()


def _base_table_query(spec: ModelSpec, db: DB) -> Any:
    q = db.table(spec.table)
    if spec.deleted_at_field is not None:
        q = q.where_null(spec.field_to_column[spec.deleted_at_field])
    return q


def _require_pk_value(instance: Any, spec: ModelSpec) -> Any:
    pk_val = getattr(instance, spec.pk_field, None)
    if pk_val is None:
        raise ValueError(f"{type(instance).__name__}.{spec.pk_field} is None.")
    return pk_val


def _coerce_route_key(raw: str, spec: ModelSpec, key_field: str) -> str | int:
    field_type = spec.field_types.get(key_field)
    if field_type is int or int in getattr(field_type, "__args__", ()):
        try:
            return int(raw)
        except ValueError as exc:
            raise NotFoundError(f"{spec.model_cls.__name__} not found.") from exc
    return raw


def _default_for_field(dc_field: dataclasses.Field[Any]) -> Any:
    if dc_field.default is not dataclasses.MISSING:
        return dc_field.default
    if dc_field.default_factory is not dataclasses.MISSING:
        return dc_field.default_factory()
    return None


def _build_hook_instance(cls: type[Any], spec: ModelSpec, payload: Mapping[str, Any]) -> Any:
    instance = object.__new__(cls)
    set_fields: set[str] = set()
    for col, val in payload.items():
        field_name = spec.column_to_field.get(col)
        if field_name is not None:
            object.__setattr__(instance, field_name, val)
            set_fields.add(field_name)
    cls_any: Any = cls
    for dc_field in dataclasses.fields(cls_any):
        if not dc_field.name.startswith("_karu_") and dc_field.name not in set_fields:
            object.__setattr__(instance, dc_field.name, _default_for_field(dc_field))
    _init_model_slots(instance)
    return instance


async def _fetch_by_pk_writer[M](cls: type[M], spec: ModelSpec, pk_val: Any, db: DB) -> M | None:
    row = await _base_table_query(spec, db).use_writer().where(spec.pk_column, pk_val).first()
    return None if row is None else hydrate_row(cls, row, db=db)


async def find[M](cls: type[M], pk: Any, *, db: DB | None = None) -> M | None:
    """Find a model by primary key (excluding soft-deleted rows)."""
    spec = model_spec(cls)
    resolved_db = _resolve_db(db)
    row = await _base_table_query(spec, resolved_db).where(spec.pk_column, pk).first()
    return None if row is None else hydrate_row(cls, row, db=resolved_db)


async def find_or_fail[M](cls: type[M], pk: Any, *, db: DB | None = None) -> M:
    """Find a model by primary key or raise HTTP 404 NotFoundError."""
    record = await find(cls, pk, db=db)
    if record is None:
        raise NotFoundError(f"{cls.__name__} not found.")
    return record


async def from_route[M](
    cls: type[M],
    req: Any,
    param: str | None = None,
    *,
    db: DB | None = None,
) -> M:
    """Resolve a model from a request route parameter (respecting soft deletes)."""
    spec = model_spec(cls)
    raw_value = req.path_value(param or snake(cls.__name__))
    if raw_value is None or raw_value == "":
        raise NotFoundError(f"{cls.__name__} not found.")
    route_key_col = getattr(cls, "__route_key__", None) or spec.pk_column
    lookup_val = _coerce_route_key(str(raw_value), spec, _find_route_key_field(spec))
    resolved_db = _resolve_db(db)
    row = await _base_table_query(spec, resolved_db).where(route_key_col, lookup_val).first()
    if row is None:
        raise NotFoundError(f"{cls.__name__} not found.")
    return hydrate_row(cls, row, db=resolved_db)


async def create[M](cls: type[M], data: Any, *, db: DB | None = None) -> M:
    """Insert a new row and return the hydrated model instance."""
    spec = model_spec(cls)
    resolved_db = _resolve_db(db)
    payload = dehydrate_insert(data, spec, now=date_now())
    pending = _build_hook_instance(cls, spec, payload)
    await fire_hook(pending, "before_create", Creating(pending))
    await fire_hook(pending, "before_save", Saving(pending))

    returning_cols = tuple(spec.field_to_column.values())
    res = await resolved_db.table(spec.table).insert(payload, returning=returning_cols)
    if res.rows:
        created = hydrate_row(cls, res.rows[0], db=resolved_db)
    else:
        pk_val = payload.get(spec.pk_column, res.lastrowid)
        if pk_val is None:
            raise RuntimeError(f"INSERT into {spec.table} returned no row or primary key.")
        row = await resolved_db.table(spec.table).use_writer().where(spec.pk_column, pk_val).first()
        fallback = {**payload, spec.pk_column: pk_val}
        created = hydrate_row(cls, row if row is not None else fallback, db=resolved_db)

    await fire_hook(created, "after_create", Created(created))
    await fire_hook(created, "after_save", Saved(created))
    return created


async def update[M](instance: M, data: Any, *, db: DB | None = None) -> M:
    """Update an existing model row and return the writer-refreshed instance."""
    cls = type(instance)
    spec = model_spec(cls)
    resolved_db = _resolve_db(db)
    pk_val = _require_pk_value(instance, spec)
    await fire_hook(instance, "before_update", Updating(instance))
    await fire_hook(instance, "before_save", Saving(instance))

    payload = dehydrate_update(data, spec, now=date_now())
    if payload:
        await resolved_db.table(spec.table).where(spec.pk_column, pk_val).update(payload)

    refreshed = await _fetch_by_pk_writer(cls, spec, pk_val, resolved_db)
    if refreshed is None:
        raise NotFoundError(f"{cls.__name__} not found.")
    await fire_hook(refreshed, "after_update", Updated(refreshed))
    await fire_hook(refreshed, "after_save", Saved(refreshed))
    return refreshed


async def save[M](instance: M, *, db: DB | None = None) -> M:
    """Persist an instance: insert when new (PK or _karu_db_id is None), else update."""
    spec = model_spec(type(instance))
    pk_val = getattr(instance, spec.pk_field, None)
    db_id = getattr(instance, "_karu_db_id", None)
    if pk_val is None or db_id is None:
        return await create(type(instance), instance, db=db)
    return await update(instance, instance, db=db)


async def delete(instance: Any, *, force: bool = False, db: DB | None = None) -> bool:
    """Soft-delete (when configured and not force) or hard-delete a model instance."""
    spec = model_spec(type(instance))
    resolved_db = _resolve_db(db)
    pk_val = _require_pk_value(instance, spec)
    await fire_hook(instance, "before_delete", Deleting(instance))

    if spec.deleted_at_field is not None and not force:
        now = date_now()
        updates: dict[str, Any] = {spec.field_to_column[spec.deleted_at_field]: now}
        if spec.updated_at_field is not None:
            updates[spec.field_to_column[spec.updated_at_field]] = now
        affected = await resolved_db.table(spec.table).where(spec.pk_column, pk_val).update(updates)
    else:
        affected = await resolved_db.table(spec.table).where(spec.pk_column, pk_val).delete()

    await fire_hook(instance, "after_delete", Deleted(instance))
    return bool(affected > 0)


async def restore[M](instance: M, *, db: DB | None = None) -> M:
    """Restore a soft-deleted model instance and return the refreshed record."""
    cls = type(instance)
    spec = model_spec(cls)
    if spec.deleted_at_field is None:
        raise ValueError(f"{cls.__name__} does not support soft deletes.")
    resolved_db = _resolve_db(db)
    pk_val = _require_pk_value(instance, spec)
    await fire_hook(instance, "before_restore", Restoring(instance))

    updates: dict[str, Any] = {spec.field_to_column[spec.deleted_at_field]: None}
    if spec.updated_at_field is not None:
        updates[spec.field_to_column[spec.updated_at_field]] = date_now()
    await resolved_db.table(spec.table).where(spec.pk_column, pk_val).update(updates)

    restored = await _fetch_by_pk_writer(cls, spec, pk_val, resolved_db)
    if restored is None:
        raise NotFoundError(f"{cls.__name__} not found.")
    await fire_hook(restored, "after_restore", Restored(restored))
    return restored


async def fresh[M](instance: M, *, db: DB | None = None) -> M | None:
    """Reload a fresh copy of instance from the primary (writer) database, or None."""
    cls = type(instance)
    spec = model_spec(cls)
    return await _fetch_by_pk_writer(cls, spec, _require_pk_value(instance, spec), _resolve_db(db))


async def refresh[M](instance: M, *, db: DB | None = None) -> M:
    """Reload instance from the primary (writer) database or raise HTTP 404."""
    reloaded = await fresh(instance, db=db)
    if reloaded is None:
        raise NotFoundError(f"{type(instance).__name__} not found.")
    return reloaded


def replicate[M](instance: M, *, omit: Sequence[str] = ()) -> M:
    """Clone a model instance with PK, timestamps, internal DB state, and omitted fields cleared."""
    cls = type(instance)
    spec = model_spec(cls)
    skip = {spec.pk_field, *omit}
    for ts in (spec.created_at_field, spec.updated_at_field, spec.deleted_at_field):
        if ts is not None:
            skip.add(ts)
    clone = object.__new__(cls)
    cls_any: Any = cls
    for dc_field in dataclasses.fields(cls_any):
        if dc_field.name.startswith("_karu_"):
            continue
        val = (
            _default_for_field(dc_field)
            if dc_field.name in skip
            else getattr(instance, dc_field.name)
        )
        object.__setattr__(clone, dc_field.name, val)
    for slot_name, default_val in (
        ("_karu_db_id", None),
        ("_karu_loaded_relations", frozenset()),
        ("_karu_aggregates", None),
    ):
        if _supports_internal_slot(cls, slot_name):
            object.__setattr__(clone, slot_name, default_val)
    return clone
