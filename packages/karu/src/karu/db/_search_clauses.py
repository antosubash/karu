"""Full-text search and pgvector distance SQL compilation helpers for Query."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.sql.elements import ColumnElement

from karu._internal.json import encode_json_str
from karu.db.dialect import Dialect, VectorType, validate_identifier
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

_LIKE_SPECIAL_RE = re.compile(r"[%_/]")

VECTOR_METRIC_OPS: dict[str, str] = {
    "cosine": "<=>",
    "l2": "<->",
    "inner_product": "<#>",
}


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
    registry: TableRegistry,
    table_name: str,
    dialect: Dialect,
    columns: tuple[str, ...],
    query: str,
    language: str,
    col_ref_fn: Any,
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

    words = [_LIKE_SPECIAL_RE.sub(r"/\g<0>", word) for word in dict.fromkeys(query.split())]
    if not words:
        return sa.false()
    # A condition for each word would take long to build, and SQLite limits how many it accepts.
    param = sa.bindparam(
        "karu_fts_words", value=encode_json_str(words), type_=sa.Text(), unique=True
    )
    word = sa.func.json_each(param).table_valued("value").alias()
    found = sa.or_(
        *(
            sa.func.coalesce(col_ref_fn(registry, table_name, col), "").icontains(
                word.c.value, escape="/"
            )
            for col in columns
        )
    )
    return ~sa.exists().select_from(word).where(~found)


def compile_vector_order(
    *, dialect: Dialect, col_expr: Any, vector_op: str, vector_literal: str
) -> Any:
    """Compile a pgvector distance ORDER BY clause or fail fast on unsupported dialects."""
    if not dialect.supports_vector:
        raise DialectCapabilityError(
            f"Vector distance ordering is not supported by dialect {dialect.name!r}."
        )
    bp = sa.bindparam("karu_vec", value=vector_literal, type_=sa.Text(), unique=True)
    return col_expr.op(vector_op)(sa.cast(bp, VectorType())).asc()
