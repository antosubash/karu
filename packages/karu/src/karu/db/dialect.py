"""SQL dialect strategies, identifier validation, and URL normalization."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.sql.elements import ColumnElement

from karu.config._paths import DB_URL_SCHEMES, db_url_problem
from karu.db.errors import DialectCapabilityError, InvalidIdentifierError
from karu.db.types import to_sqlite_number

__all__ = [
    "Dialect",
    "PostgresDialect",
    "SQLiteDialect",
    "VectorType",
    "ensure_sqlite_parent_dir",
    "get_dialect",
    "normalize_db_url",
    "raw_bind_type",
    "validate_identifier",
]


def ensure_sqlite_parent_dir(sa_url: str) -> None:
    """Create the parent directory for a file-based SQLite URL if missing."""
    db_path = sa.make_url(sa_url).database
    if not db_path or db_path == ":memory:" or db_path.startswith("file:"):
        return
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)


_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?")
_JSON_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")
_MAX_CACHED_IDENTIFIER = 128


@lru_cache(maxsize=512)
def _is_valid_identifier(name: str) -> bool:
    return _IDENTIFIER.fullmatch(name) is not None


def validate_identifier(name: str) -> str:
    """Validate an SQL identifier ('col' or 'table.col') against injection."""
    if not isinstance(name, str):
        raise InvalidIdentifierError(f"Invalid SQL identifier: {name!r}")
    valid = (
        _is_valid_identifier(name)
        if type(name) is str and len(name) <= _MAX_CACHED_IDENTIFIER
        else _IDENTIFIER.fullmatch(name) is not None
    )
    if not valid:
        raise InvalidIdentifierError(f"Invalid SQL identifier: {name!r}")
    return name


def _validate_json_path(path: str) -> tuple[str, ...]:
    if not isinstance(path, str) or not path:
        raise InvalidIdentifierError(f"Invalid JSON path: {path!r}")
    parts = path.split(".")
    if any(not _JSON_SEGMENT.fullmatch(part) for part in parts):
        raise InvalidIdentifierError(f"Invalid JSON path: {path!r}")
    return tuple(parts)


def normalize_db_url(raw_url: str) -> tuple[str, str]:
    """Normalize a database URL to an async SQLAlchemy URL and dialect name."""
    scheme, sep, rest = raw_url.strip().partition("://")
    if sep and scheme in DB_URL_SCHEMES:
        driver, dialect = DB_URL_SCHEMES[scheme]
        return f"{driver}://{rest}", dialect
    raise DialectCapabilityError(f"Unsupported database URL {db_url_problem(raw_url) or 'value'}")


class VectorType(sa.types.UserDefinedType[Any]):
    """pgvector column type: ``vector(N)``, or ``vector`` without dimensions."""

    cache_ok = True

    def __init__(self, dimensions: int | str | None = None) -> None:
        self.dimensions = None if dimensions is None else int(dimensions)
        if self.dimensions is not None and self.dimensions <= 0:
            raise ValueError(f"vector dimensions must be positive, got {dimensions}.")

    def get_col_spec(self, **_kw: Any) -> str:
        return "vector" if self.dimensions is None else f"vector({self.dimensions})"


class RawDecimal(sa.types.TypeDecorator[Any]):
    """A Decimal in raw SQL, sent to SQLite as a number."""

    impl = sa.types.NullType
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: sa.Dialect) -> Any:
        return to_sqlite_number(value) if dialect.name == "sqlite" else value


def raw_bind_type(val: Any) -> sa.types.TypeEngine[Any] | None:
    """Return the type to bind a raw SQL parameter with, or None to let SQLAlchemy choose."""
    if isinstance(val, Decimal):
        return RawDecimal()
    return sa.types.NULLTYPE if isinstance(val, (date, time, UUID)) else None


@dataclass(frozen=True, slots=True)
class Dialect:
    """Base dialect strategy describing capabilities and SQL generation helpers."""

    name: str
    supports_concurrent_index: bool
    supports_vector: bool
    supports_returning: bool

    def build_in_predicate(
        self,
        col_expr: ColumnElement[Any],
        vals: Sequence[Any],
        *,
        negate: bool = False,
    ) -> ColumnElement[bool]:
        raise NotImplementedError

    def build_json_extract(
        self,
        col_expr: ColumnElement[Any],
        path: str,
    ) -> ColumnElement[Any]:
        raise NotImplementedError

    def build_upsert(
        self,
        table: sa.Table,
        conflict_cols: Sequence[str],
        update_cols: Sequence[str],
    ) -> Any:
        """Build INSERT ... ON CONFLICT; the rows are passed when it is executed."""
        insert = postgresql.insert if self.name == "postgresql" else sqlite.insert
        stmt: Any = insert(table)
        if update_cols:
            return stmt.on_conflict_do_update(
                index_elements=list(conflict_cols),
                set_={col: stmt.excluded[col] for col in update_cols},
            )
        return stmt.on_conflict_do_nothing(index_elements=list(conflict_cols))


@dataclass(frozen=True, slots=True)
class SQLiteDialect(Dialect):
    """SQLite (aiosqlite) dialect implementation."""

    name: str = "sqlite"
    supports_concurrent_index: bool = False
    supports_vector: bool = False
    supports_returning: bool = True

    def build_in_predicate(
        self,
        col_expr: ColumnElement[Any],
        vals: Sequence[Any],
        *,
        negate: bool = False,
    ) -> ColumnElement[bool]:
        return col_expr.not_in(vals) if negate else col_expr.in_(vals)

    def build_json_extract(
        self,
        col_expr: ColumnElement[Any],
        path: str,
    ) -> ColumnElement[Any]:
        parts = _validate_json_path(path)
        json_path = "$." + ".".join(parts)
        return sa.func.json_extract(col_expr, sa.bindparam("karu_jp", value=json_path, unique=True))


@dataclass(frozen=True, slots=True)
class PostgresDialect(Dialect):
    """PostgreSQL (psycopg3) dialect implementation."""

    name: str = "postgresql"
    supports_concurrent_index: bool = True
    supports_vector: bool = True
    supports_returning: bool = True

    def build_in_predicate(
        self,
        col_expr: ColumnElement[Any],
        vals: Sequence[Any],
        *,
        negate: bool = False,
    ) -> ColumnElement[bool]:
        items = list(vals)
        if not items:
            return sa.true() if negate else sa.false()
        has_null = any(v is None for v in items)
        non_null = [v for v in items if v is not None]
        if negate and has_null:
            return sa.false()
        if not non_null:
            return sa.false()
        if len({type(v) for v in non_null}) > 1:  # an array has one element type
            binds = [
                sa.bindparam("karu_in", value=v, unique=True, type_=sa.types.NULLTYPE)
                for v in non_null
            ]
            return col_expr.not_in(binds) if negate else col_expr.in_(binds)
        # Untyped, so PostgreSQL reads the array as the column's type.
        bp = sa.bindparam("karu_any", value=non_null, unique=True, type_=sa.types.NULLTYPE)
        pred = col_expr == sa.any_(bp)
        return sa.not_(pred) if negate else pred

    def build_json_extract(
        self,
        col_expr: ColumnElement[Any],
        path: str,
    ) -> ColumnElement[Any]:
        parts = _validate_json_path(path)
        return sa.func.jsonb_extract_path_text(sa.cast(col_expr, postgresql.JSONB), *parts)


def get_dialect(name: str) -> Dialect:
    """Return the Dialect instance for a normalized dialect name."""
    if name == "sqlite":
        return SQLiteDialect()
    if name == "postgresql":
        return PostgresDialect()
    raise DialectCapabilityError(f"Unsupported database dialect: {name!r}")
