"""Shared internal helpers for karu.model modules."""

from __future__ import annotations

import types
import typing
from collections.abc import Iterable
from typing import TYPE_CHECKING, Annotated, Any, get_args, get_origin

from karu.db import current as current_db

if TYPE_CHECKING:
    from karu.db import DB, Query
    from karu.model.meta import ModelSpec

__all__ = [
    "apply_soft_delete",
    "base_table_query",
    "contains_wrapper",
    "dedupe_preserve_order",
    "is_union_type",
    "resolve_db",
    "soft_delete_column",
    "strip_optional",
    "unwrap_annotated",
]


def resolve_db(db: DB | None = None, caller: str = "karu.model helpers") -> DB:
    """Return ``db`` if explicitly provided, else the active scoped DB connection."""
    if db is not None:
        return db
    return current_db(caller, hint=f"pass `db=` to {caller}")


def is_union_type(tp: Any) -> bool:
    """Return True if ``tp`` is a PEP 604 union or ``typing.Union``."""
    return get_origin(tp) in (types.UnionType, typing.Union)


def strip_optional(tp: Any) -> Any:
    """Unwrap ``T | None`` / ``Optional[T]`` to ``T``, leaving other types unchanged."""
    if is_union_type(tp):
        non_none = [arg for arg in get_args(tp) if arg is not type(None)]
        if len(non_none) == 1:
            return non_none[0]
    return tp


def unwrap_annotated(hint: Any) -> tuple[Any, tuple[Any, ...]]:
    """Split Annotated[T, meta...] into (T, (meta...))."""
    if get_origin(hint) is Annotated:
        args = get_args(hint)
        return args[0], args[1:]
    return hint, ()


def contains_wrapper(tp: Any, target: type[Any]) -> bool:
    """Return True if tp is target or a Union/Optional containing target."""
    if tp is target or get_origin(tp) is target:
        return True
    if is_union_type(tp):
        return any(arg is not type(None) and contains_wrapper(arg, target) for arg in get_args(tp))
    return False


def dedupe_preserve_order(values: Iterable[Any]) -> list[Any]:
    """Return unique non-None items from ``values`` preserving first-seen order."""
    out: list[Any] = []
    seen: set[Any] = set()
    for val in values:
        if val is not None and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def soft_delete_column(spec: ModelSpec) -> str | None:
    """Return the soft-delete database column name for ``spec``, if configured."""
    if spec.deleted_at_field is None:
        return None
    return spec.field_to_column[spec.deleted_at_field]


def apply_soft_delete(q: Query, spec: ModelSpec, *, mode: str = "without") -> Query:
    """Apply soft-delete filtering (``without``/``only``/``with``) to a Query."""
    del_col = soft_delete_column(spec)
    if del_col is None:
        return q
    if mode == "without":
        return q.where_null(del_col)
    if mode == "only":
        return q.where_not_null(del_col)
    return q


def base_table_query(spec: ModelSpec, db: DB) -> Query:
    """Return a base table Query filtered to non-soft-deleted rows when configured."""
    return apply_soft_delete(db.table(spec.table), spec)
