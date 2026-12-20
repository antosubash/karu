"""Shared internal helpers for karu.model modules."""

from __future__ import annotations

import types
import typing
from collections.abc import Iterable
from typing import Any, get_args, get_origin

from karu.db import DB, Query
from karu.db import current as current_db
from karu.model.meta import ModelSpec

__all__ = ["base_table_query", "dedupe_preserve_order", "resolve_db", "strip_optional"]


def resolve_db(db: DB | None = None) -> DB:
    """Return ``db`` if explicitly provided, else the active scoped DB connection."""
    return db if db is not None else current_db()


def strip_optional(tp: Any) -> Any:
    """Unwrap ``T | None`` / ``Optional[T]`` to ``T``, leaving other types unchanged."""
    if get_origin(tp) in (types.UnionType, typing.Union):
        non_none = [arg for arg in get_args(tp) if arg is not type(None)]
        if len(non_none) == 1:
            return non_none[0]
    return tp


def dedupe_preserve_order(values: Iterable[Any]) -> list[Any]:
    """Return unique non-None items from ``values`` preserving first-seen order."""
    out: list[Any] = []
    seen: set[Any] = set()
    for val in values:
        if val is not None and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def base_table_query(spec: ModelSpec, db: DB) -> Query:
    """Return a base table Query filtered to non-soft-deleted rows when configured."""
    q = db.table(spec.table)
    if spec.deleted_at_field is not None:
        q = q.where_null(spec.field_to_column[spec.deleted_at_field])
    return q
