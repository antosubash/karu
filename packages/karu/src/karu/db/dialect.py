"""SQL dialect strategies, identifier validation, and URL normalization."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.sql.elements import ColumnElement

from karu.db.errors import DialectCapabilityError, InvalidIdentifierError

__all__ = [
    "Dialect",
    "PostgresDialect",
    "SQLiteDialect",
    "ensure_sqlite_parent_dir",
    "get_dialect",
    "normalize_db_url",
    "validate_identifier",
]


def ensure_sqlite_parent_dir(sa_url: str) -> None:
    """Create the parent directory for a file-based SQLite URL if missing."""
    db_path = sa.make_url(sa_url).database
    if not db_path or db_path == ":memory:" or db_path.startswith("file:"):
        return
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)


_IDENT_SEGMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_JSON_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")


def validate_identifier(name: str) -> str:
    """Validate an SQL identifier ('col' or 'table.col') against injection."""
    if not isinstance(name, str) or not name:
        raise InvalidIdentifierError(f"Invalid SQL identifier: {name!r}")
    parts = name.split(".")
    if len(parts) > 2 or any(not _IDENT_SEGMENT.fullmatch(part) for part in parts):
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
    url = raw_url.strip()
    if url.startswith("postgresql+psycopg://"):
        return url, "postgresql"
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url.removeprefix("postgres://"), "postgresql"
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://"), "postgresql"
    if url.startswith("sqlite+aiosqlite://"):
        return url, "sqlite"
    if url.startswith("sqlite://"):
        return "sqlite+aiosqlite://" + url.removeprefix("sqlite://"), "sqlite"
    scheme = url.split("://", 1)[0] if "://" in url else url
    if scheme in {"postgresql+asyncpg", "postgres+asyncpg"}:
        raise DialectCapabilityError(
            f"Unsupported database URL scheme: {scheme!r}. "
            "Karu's postgres extra uses psycopg: use 'postgresql://' or 'postgresql+psycopg://'."
        )
    raise DialectCapabilityError(f"Unsupported database URL scheme: {scheme!r}")


def _infer_pg_array_type(vals: Sequence[Any]) -> sa.types.TypeEngine[Any]:
    sample = next((v for v in vals if v is not None), None)
    if sample is None:
        return sa.Text()
    if isinstance(sample, bool):
        return sa.Boolean()
    if isinstance(sample, int):
        return sa.BigInteger()
    if isinstance(sample, float):
        return sa.Float()
    if isinstance(sample, Decimal):
        return sa.Numeric()
    if isinstance(sample, UUID):
        return postgresql.UUID(as_uuid=True)
    return sa.Text()


@dataclass(frozen=True, slots=True)
class Dialect:
    """Base dialect strategy describing capabilities and SQL generation helpers."""

    name: str
    in_chunk_size: int | None
    supports_any_array: bool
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
        rows: Sequence[dict[str, Any]],
        conflict_cols: Sequence[str],
        update_cols: Sequence[str],
        returning_cols: Sequence[str],
    ) -> Any:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class SQLiteDialect(Dialect):
    """SQLite (aiosqlite) dialect implementation."""

    name: str = "sqlite"
    in_chunk_size: int | None = 500
    supports_any_array: bool = False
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
        items = list(vals)
        if not items:
            return sa.true() if negate else sa.false()
        size = self.in_chunk_size or 500
        chunks = [items[i : i + size] for i in range(0, len(items), size)]
        if negate:
            if len(chunks) == 1:
                return col_expr.not_in(chunks[0])
            return sa.and_(*(col_expr.not_in(chunk) for chunk in chunks))
        if len(chunks) == 1:
            return col_expr.in_(chunks[0])
        return sa.or_(*(col_expr.in_(chunk) for chunk in chunks))

    def build_json_extract(
        self,
        col_expr: ColumnElement[Any],
        path: str,
    ) -> ColumnElement[Any]:
        parts = _validate_json_path(path)
        json_path = "$." + ".".join(parts)
        return sa.func.json_extract(col_expr, sa.bindparam("karu_jp", value=json_path, unique=True))

    def build_upsert(
        self,
        table: sa.Table,
        rows: Sequence[dict[str, Any]],
        conflict_cols: Sequence[str],
        update_cols: Sequence[str],
        returning_cols: Sequence[str],
    ) -> Any:
        stmt = sqlite.insert(table).values(list(rows))
        if update_cols:
            stmt = stmt.on_conflict_do_update(
                index_elements=list(conflict_cols),
                set_={col: stmt.excluded[col] for col in update_cols},
            )
        else:
            stmt = stmt.on_conflict_do_nothing(index_elements=list(conflict_cols))
        if returning_cols:
            stmt = stmt.returning(*(sa.column(c) for c in returning_cols))
        return stmt


@dataclass(frozen=True, slots=True)
class PostgresDialect(Dialect):
    """PostgreSQL (psycopg3) dialect implementation."""

    name: str = "postgresql"
    in_chunk_size: int | None = None
    supports_any_array: bool = True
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
        elem_type = _infer_pg_array_type(non_null)
        bp = sa.bindparam("karu_any", value=non_null, unique=True, type_=sa.ARRAY(elem_type))
        pred = col_expr == sa.any_(bp)
        return sa.not_(pred) if negate else pred

    def build_json_extract(
        self,
        col_expr: ColumnElement[Any],
        path: str,
    ) -> ColumnElement[Any]:
        parts = _validate_json_path(path)
        return sa.func.jsonb_extract_path_text(sa.cast(col_expr, postgresql.JSONB), *parts)

    def build_upsert(
        self,
        table: sa.Table,
        rows: Sequence[dict[str, Any]],
        conflict_cols: Sequence[str],
        update_cols: Sequence[str],
        returning_cols: Sequence[str],
    ) -> Any:
        stmt = postgresql.insert(table).values(list(rows))
        if update_cols:
            stmt = stmt.on_conflict_do_update(
                index_elements=list(conflict_cols),
                set_={col: stmt.excluded[col] for col in update_cols},
            )
        else:
            stmt = stmt.on_conflict_do_nothing(index_elements=list(conflict_cols))
        if returning_cols:
            stmt = stmt.returning(*(sa.column(c) for c in returning_cols))
        return stmt


def get_dialect(name: str) -> Dialect:
    """Return the Dialect instance for a normalized dialect name."""
    if name == "sqlite":
        return SQLiteDialect()
    if name == "postgresql":
        return PostgresDialect()
    raise DialectCapabilityError(f"Unsupported database dialect: {name!r}")
