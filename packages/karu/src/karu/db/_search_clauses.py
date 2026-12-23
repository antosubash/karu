"""Full-text search and pgvector distance SQL compilation helpers for Query."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.sql.elements import ColumnElement

from karu.db.dialect import Dialect, validate_identifier
from karu.db.errors import DialectCapabilityError, InvalidIdentifierError
from karu.db.registry import TableRegistry
from karu.db.types import Vector

__all__ = [
    "VECTOR_METRIC_OPS",
    "coerce_vector_literal",
    "compile_full_text_clause",
    "compile_vector_order",
    "normalize_fts_columns",
    "validate_fts_language",
    "validate_vector_metric",
]

_FTS_LANGUAGE_RE = re.compile(r"^[A-Za-z0-9_]+$")

VECTOR_METRIC_OPS: dict[str, str] = {
    "cosine": "<=>",
    "l2": "<->",
    "inner_product": "<#>",
}


class _PgVectorType(sa.types.UserDefinedType[Any]):
    """SQLAlchemy type stub emitting ``CAST(:param AS vector)`` for pgvector."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        del kw
        return "vector"


_PG_VECTOR_TYPE = _PgVectorType()


def normalize_fts_columns(columns: str | Sequence[str]) -> tuple[str, ...]:
    """Validate and normalize one or more column identifiers for full-text search."""
    if isinstance(columns, str):
        return (validate_identifier(columns),)
    cols = tuple(columns)
    if not cols:
        raise ValueError("where_full_text() requires at least one column.")
    return tuple(validate_identifier(col) for col in cols)


def validate_fts_language(language: str) -> str:
    """Validate a PostgreSQL text search configuration name against a strict allowlist."""
    if not isinstance(language, str) or not _FTS_LANGUAGE_RE.fullmatch(language):
        raise InvalidIdentifierError(f"Invalid full-text search language: {language!r}")
    return language


def validate_vector_metric(metric: str) -> str:
    """Validate a vector distance metric name and return its pgvector SQL operator."""
    norm = metric.strip().lower() if isinstance(metric, str) else ""
    op = VECTOR_METRIC_OPS.get(norm)
    if op is None:
        raise ValueError(
            f"Unsupported vector distance metric {metric!r}; "
            "expected 'cosine', 'l2', or 'inner_product'."
        )
    return op


def coerce_vector_literal(vector: Sequence[float] | Vector) -> str:
    """Validate a non-empty sequence of finite floats and return its pgvector text literal."""
    if isinstance(vector, Vector):
        return vector.to_pg_literal()
    if isinstance(vector, (str, bytes, bytearray)):
        raise TypeError("vector must be a sequence of finite floats, not str/bytes.")
    return Vector(tuple(vector)).to_pg_literal()


def compile_full_text_clause(
    *,
    registry: TableRegistry | None,
    table_name: str,
    dialect: Dialect,
    columns: tuple[str, ...],
    query: str,
    language: str,
    col_ref_fn: Any,
    escape_like_fn: Any,
) -> ColumnElement[bool]:
    """Compile a full-text search predicate for PostgreSQL tsvector or SQLite LIKE fallback."""
    if dialect.name == "postgresql":
        coalesced = [
            sa.func.coalesce(col_ref_fn(registry, table_name, col), sa.literal_column("''"))
            for col in columns
        ]
        doc_expr: Any = coalesced[0]
        for extra in coalesced[1:]:
            doc_expr = doc_expr.op("||")(sa.literal_column("' '")).op("||")(extra)
        lang_lit = sa.literal_column(f"'{language}'")
        q_param = sa.bindparam("karu_fts_q", value=query, type_=sa.Text(), unique=True)
        return sa.func.to_tsvector(lang_lit, doc_expr).op("@@")(
            sa.func.plainto_tsquery(lang_lit, q_param)
        )

    tokens = [tok for tok in query.split() if tok]
    if not tokens:
        return sa.false()
    token_preds: list[ColumnElement[bool]] = []
    for tok in tokens:
        pattern = f"%{escape_like_fn(tok)}%"
        col_preds = [
            col_ref_fn(registry, table_name, col).ilike(pattern, escape="\\") for col in columns
        ]
        token_preds.append(sa.or_(*col_preds) if len(col_preds) > 1 else col_preds[0])
    return sa.and_(*token_preds) if len(token_preds) > 1 else token_preds[0]


def compile_vector_order(
    *,
    registry: TableRegistry | None,
    table_name: str,
    dialect: Dialect,
    col: str,
    vector_op: str,
    vector_literal: str,
    col_ref_fn: Any,
) -> Any:
    """Compile a pgvector distance ORDER BY clause or fail fast on unsupported dialects."""
    if not dialect.supports_vector:
        raise DialectCapabilityError(
            f"Vector distance ordering is not supported by dialect {dialect.name!r}."
        )
    bp = sa.bindparam("karu_vec", value=vector_literal, type_=sa.Text(), unique=True)
    return col_ref_fn(registry, table_name, col).op(vector_op)(sa.cast(bp, _PG_VECTOR_TYPE)).asc()
