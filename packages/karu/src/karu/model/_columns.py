"""Column metadata markers, annotation helpers, and table-name inference."""

from __future__ import annotations

import dataclasses
import re
import types
import typing
from dataclasses import dataclass
from typing import Annotated, Any, get_args, get_origin

from karu.str.case import snake

__all__ = [
    "Column",
    "contains_wrapper",
    "created_at_col",
    "encrypted",
    "hidden",
    "infer_table_name",
    "json_col",
    "merge_column_meta",
    "pk",
    "soft_delete_col",
    "ulid_pk",
    "unwrap_annotated",
    "updated_at_col",
    "uuid7_pk",
]

_CONSONANT_Y_RE = re.compile(r"[^aeiou]y$")


@dataclass(frozen=True, slots=True)
class Column:
    """Field metadata declared via Annotated[T, Column(...)] on a Karu model."""

    name: str | None = None
    primary_key: bool = False
    auto_increment: bool = False
    uuid7: bool = False
    ulid: bool = False
    hidden: bool = False
    encrypted: bool = False
    json: bool = False
    created_at: bool = False
    updated_at: bool = False
    deleted_at: bool = False


def pk(*, name: str | None = None, auto_increment: bool = True) -> Column:
    """Mark a field as an auto-incrementing primary key column."""
    return Column(name=name, primary_key=True, auto_increment=auto_increment)


def uuid7_pk(*, name: str | None = None) -> Column:
    """Mark a field as a UUIDv7 string primary key column."""
    return Column(name=name, primary_key=True, uuid7=True)


def ulid_pk(*, name: str | None = None) -> Column:
    """Mark a field as a lowercase ULID string primary key column."""
    return Column(name=name, primary_key=True, ulid=True)


def hidden(*, name: str | None = None) -> Column:
    """Mark a field as hidden from JSON serialization."""
    return Column(name=name, hidden=True)


def encrypted(*, name: str | None = None) -> Column:
    """Mark a field for transparent AES-256-GCM encryption at rest."""
    return Column(name=name, encrypted=True)


def json_col(*, name: str | None = None) -> Column:
    """Mark a field as a JSON-encoded column."""
    return Column(name=name, json=True)


def created_at_col(*, name: str | None = None) -> Column:
    """Mark a field as the automatic creation timestamp column."""
    return Column(name=name, created_at=True)


def updated_at_col(*, name: str | None = None) -> Column:
    """Mark a field as the automatic update timestamp column."""
    return Column(name=name, updated_at=True)


def soft_delete_col(*, name: str | None = None) -> Column:
    """Mark a field as the soft-delete timestamp column."""
    return Column(name=name, deleted_at=True)


def _pluralize(word: str) -> str:
    if not word:
        return word
    if _CONSONANT_Y_RE.search(word):
        return word[:-1] + "ies"
    if word.endswith(("s", "x", "z", "ch", "sh")):
        return word + "zes" if word.endswith("z") and not word.endswith("zz") else word + "es"
    return word + "s"


def infer_table_name(cls: type[Any]) -> str:
    """Return explicit __table__ or pluralized snake_case class name."""
    explicit = getattr(cls, "__table__", None)
    if isinstance(explicit, str) and explicit:
        return explicit
    return _pluralize(snake(cls.__name__))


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
    if get_origin(tp) in (types.UnionType, typing.Union):
        return any(arg is not type(None) and contains_wrapper(arg, target) for arg in get_args(tp))
    return False


def merge_column_meta(items: tuple[Any, ...]) -> tuple[Column, Any | None]:
    """Merge multiple Column markers in an Annotated[...] type and detect relation metadata."""
    meta_kwargs: dict[str, Any] = {}
    relation_meta: Any | None = None
    for item in items:
        if isinstance(item, Column):
            for field in dataclasses.fields(Column):
                val = getattr(item, field.name)
                if field.name == "name":
                    if val is not None:
                        meta_kwargs["name"] = val
                elif val:
                    meta_kwargs[field.name] = True
        elif getattr(item, "__karu_relation__", False):
            relation_meta = item
    return Column(**meta_kwargs), relation_meta
