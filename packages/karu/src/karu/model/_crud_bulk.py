"""Bulk insert, upsert, and lookup-validated conditional write helpers for karu.model."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from karu.date import now as date_now
from karu.db import DB, UniqueViolationError
from karu.model.hydrate import dehydrate_insert, dehydrate_update, hydrate_row
from karu.model.meta import ModelSpec, model_spec

__all__ = [
    "first_or_create",
    "insert_many",
    "update_or_create",
    "update_or_insert",
    "upsert",
]


def _apply_lookup(q: Any, spec: ModelSpec, lookup: Mapping[str, Any]) -> Any:
    for key, val in lookup.items():
        col = spec.field_to_column.get(key, key)
        q = q.where_null(col) if val is None else q.where(col, val)
    return q


def _require_lookup(lookup: Mapping[str, Any], fn_name: str) -> None:
    if not lookup:
        raise ValueError(f"{fn_name}() requires non-empty lookup criteria.")


def _base_query(spec: ModelSpec, db: DB) -> Any:
    q = db.table(spec.table)
    if spec.deleted_at_field is not None:
        q = q.where_null(spec.field_to_column[spec.deleted_at_field])
    return q


async def _run_guarded_insert[T](db: DB, fn: Callable[[], Awaitable[T]]) -> T:
    """Wrap speculative INSERT in a savepoint so UniqueViolationError leaves outer tx healthy."""
    tx = db.active_tx()
    if tx is not None and not (tx.statement_savepoints and db.dialect.name == "postgresql"):
        async with db.transaction():
            return await fn()
    return await fn()


async def insert_many(
    cls: type[Any],
    rows: Sequence[Any],
    *,
    db: DB | None = None,
) -> int:
    """Bulk-insert multiple rows sharing a single timestamp and return row count."""
    if not rows:
        return 0
    from karu.model.crud import _resolve_db

    spec = model_spec(cls)
    resolved_db = _resolve_db(db)
    now = date_now()
    payloads = [dehydrate_insert(row, spec, now=now) for row in rows]
    res = await resolved_db.table(spec.table).insert_many(payloads)
    return len(payloads) if res.rowcount < 0 else int(res.rowcount)


async def first_or_create[M](
    cls: type[M],
    lookup: Mapping[str, Any],
    defaults: Mapping[str, Any] | None = None,
    *,
    db: DB | None = None,
) -> tuple[M, bool]:
    """Return (existing, False) matching lookup, or create with lookup|defaults."""
    _require_lookup(lookup, "first_or_create")
    from karu.model.crud import _resolve_db, create

    spec = model_spec(cls)
    resolved_db = _resolve_db(db)
    existing = await _apply_lookup(_base_query(spec, resolved_db), spec, lookup).first()
    if existing is not None:
        return hydrate_row(cls, existing, db=resolved_db), False
    try:
        created = await _run_guarded_insert(
            resolved_db, lambda: create(cls, {**lookup, **(defaults or {})}, db=resolved_db)
        )
        return created, True
    except UniqueViolationError:
        raced = await _apply_lookup(
            _base_query(spec, resolved_db).use_writer(), spec, lookup
        ).first()
        if raced is not None:
            return hydrate_row(cls, raced, db=resolved_db), False
        raise


async def update_or_create[M](
    cls: type[M],
    lookup: Mapping[str, Any],
    values: Mapping[str, Any] | None = None,
    *,
    db: DB | None = None,
) -> tuple[M, bool]:
    """Find by lookup and update with values, or create with lookup|values."""
    _require_lookup(lookup, "update_or_create")
    from karu.model.crud import _resolve_db, create, update

    spec = model_spec(cls)
    resolved_db = _resolve_db(db)
    vals = dict(values or {})
    existing = await _apply_lookup(_base_query(spec, resolved_db), spec, lookup).first()
    if existing is not None:
        updated = await update(hydrate_row(cls, existing, db=resolved_db), vals, db=resolved_db)
        return updated, False
    try:
        created = await _run_guarded_insert(
            resolved_db, lambda: create(cls, {**lookup, **vals}, db=resolved_db)
        )
        return created, True
    except UniqueViolationError:
        raced = await _apply_lookup(
            _base_query(spec, resolved_db).use_writer(), spec, lookup
        ).first()
        if raced is not None:
            updated = await update(hydrate_row(cls, raced, db=resolved_db), vals, db=resolved_db)
            return updated, False
        raise


async def update_or_insert(
    cls: type[Any],
    lookup: Mapping[str, Any],
    values: Mapping[str, Any] | None = None,
    *,
    db: DB | None = None,
) -> bool:
    """Update matching row or insert new row. Returns True if inserted, False if updated."""
    _require_lookup(lookup, "update_or_insert")
    from karu.model.crud import _resolve_db

    spec = model_spec(cls)
    resolved_db = _resolve_db(db)
    vals = dict(values or {})
    existing = await _apply_lookup(_base_query(spec, resolved_db), spec, lookup).first()
    now = date_now()
    if existing is not None:
        payload = dehydrate_update(vals, spec, now=now)
        if payload:
            await _apply_lookup(_base_query(spec, resolved_db), spec, lookup).update(payload)
        return False
    payload = dehydrate_insert({**lookup, **vals}, spec, now=now)
    try:
        await _run_guarded_insert(
            resolved_db, lambda: resolved_db.table(spec.table).insert(payload)
        )
        return True
    except UniqueViolationError:
        raced = await _apply_lookup(
            _base_query(spec, resolved_db).use_writer(), spec, lookup
        ).first()
        if raced is None:
            raise
        upd_payload = dehydrate_update(vals, spec, now=now)
        if upd_payload:
            await _apply_lookup(_base_query(spec, resolved_db), spec, lookup).update(upd_payload)
        return False


async def upsert(
    cls: type[Any],
    rows: Sequence[Any],
    conflict_cols: Sequence[str],
    update_cols: Sequence[str] = (),
    *,
    db: DB | None = None,
) -> int:
    """Upsert rows on conflict_cols and return affected row count."""
    if not rows:
        return 0
    from karu.model.crud import _resolve_db

    spec = model_spec(cls)
    resolved_db = _resolve_db(db)
    now = date_now()
    payloads = [dehydrate_insert(row, spec, now=now) for row in rows]
    c_cols = tuple(spec.field_to_column.get(c, c) for c in conflict_cols)
    u_cols = tuple(spec.field_to_column.get(c, c) for c in update_cols)
    if resolved_db.dialect.supports_returning:
        res = await resolved_db.table(spec.table).upsert(
            payloads, c_cols, u_cols, returning=(spec.pk_column,)
        )
        return len(res.rows)
    res = await resolved_db.table(spec.table).upsert(payloads, c_cols, u_cols)
    return len(payloads) if res.rowcount < 0 else int(res.rowcount)
