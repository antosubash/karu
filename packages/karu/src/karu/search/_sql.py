"""SQL for filtering, sorting and faceting on the fields of stored search documents.

The rules match ``MemorySearchEngine``: a filter on a list field matches any of its items, numbers
sort before text, text sorts case-insensitively, and documents without the field sort last.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from karu._internal.json import encode_json_str
from karu.db._search_clauses import coerce_vector_literal, validate_vector_metric
from karu.db.types import RawExpr, raw

__all__ = [
    "facet_columns",
    "field_filter",
    "field_order",
    "text_match",
    "text_score",
    "vector_score",
]


def _key(dialect: str, name: str) -> str:
    """Return the bound value that finds a field: its name, or a JSON path on SQLite."""
    return name if dialect == "postgresql" else f"$.{encode_json_str(name)}"


def _field(param: str) -> str:
    """The JSON value of a field on PostgreSQL, or SQL ``NULL`` when the document lacks it."""
    return f"(CAST(payload_json AS jsonb) -> CAST(:{param} AS text))"


def field_filter(dialect: str, name: str, value: Any, position: int) -> RawExpr:
    """Match documents whose field equals ``value``, or is a list containing it."""
    key, val = f"filter_name_{position}", f"filter_value_{position}"
    is_container = isinstance(value, (dict, list))
    params: dict[str, Any] = {key: _key(dialect, name)}
    if dialect == "postgresql":
        # For a plain value, @> is true for the value itself and for a list with it.
        operator = "=" if is_container else "@>"
        params[val] = encode_json_str(value)
        return raw(f"coalesce({_field(key)}, 'null') {operator} CAST(:{val} AS jsonb)", params)
    kind = f"json_type(payload_json, :{key})"
    if is_container:
        params[val] = encode_json_str(value)
        return raw(
            f"{kind} IN ('array', 'object') AND json_extract(payload_json, :{key}) = :{val}", params
        )
    # json_each() yields a plain value as one row, and a list as one row for each item.
    has_item = (
        f"{kind} <> 'object' AND EXISTS (SELECT 1 FROM json_each(payload_json, :{key}) AS item "  # noqa: S608
        "WHERE item.type IN "
    )
    if value is None:
        return raw(f"({kind} IS NULL OR {has_item} ('null')))", params)
    if isinstance(value, bool):
        return raw(f"{has_item} ('{str(value).lower()}'))", params)
    # SQLite reads integers beyond 64 bits in JSON as floats.
    is_huge = isinstance(value, int) and not -(2**63) <= value < 2**63
    params[val] = float(value) if is_huge else value
    types = "'text'" if isinstance(value, str) else "'integer', 'real'"
    return raw(f"{has_item} ({types}) AND item.value = :{val})", params)


def field_order(
    dialect: str, name: str, direction: str, position: int
) -> list[tuple[RawExpr, str]]:
    """Order documents by a field, with those that lack it last in either direction."""
    key = f"order_name_{position}"
    if dialect == "postgresql":
        kind = f"jsonb_typeof({_field(key)})"
        text = f"({_field(key)} #>> '{{}}')"
        number = (
            f"CASE {kind} WHEN 'number' THEN CAST({text} AS numeric) "
            f"WHEN 'boolean' THEN CAST(CAST({text} AS boolean) AS integer) END"
        )
        numeric_kinds = "'number', 'boolean'"
    else:
        kind = f"json_type(payload_json, :{key})"
        text = f"json_extract(payload_json, :{key})"
        numeric_kinds = "'integer', 'real', 'true', 'false'"
        number = f"CASE WHEN {kind} IN ({numeric_kinds}) THEN {text} END"
    params = {key: _key(dialect, name)}
    return [
        (raw(f"CASE WHEN coalesce({kind}, 'null') = 'null' THEN 1 ELSE 0 END", params), "asc"),
        (raw(f"CASE WHEN {kind} IN ({numeric_kinds}) THEN 0 ELSE 1 END", params), direction),
        (raw(number, params), direction),
        (raw(f"lower({text})", params), direction),
    ]


def facet_columns(dialect: str, name: str) -> tuple[RawExpr, RawExpr]:
    """Select a field's distinct values as JSON text, each with its number of documents."""
    if dialect == "postgresql":
        value = f"CAST({_field('facet_name')} AS text)"
    else:
        kind = "json_type(payload_json, :facet_name)"
        value = (
            f"CASE WHEN {kind} IN ('true', 'false') THEN {kind} "
            "ELSE json_quote(json_extract(payload_json, :facet_name)) END"
        )
    params = {"facet_name": _key(dialect, name)}
    return raw(f"{value} AS value", params), raw(
        f"count(*) OVER (PARTITION BY {value}) AS documents", params
    )


def _words_query(language: str, param: str) -> str:
    return f"plainto_tsquery('{language}', :{param})"


def text_match(query: str, language: str) -> RawExpr:
    """Match documents with every word of ``query`` through PostgreSQL's full-text index."""
    return raw(f"body_words @@ {_words_query(language, 'match_query')}", {"match_query": query})


def text_score(dialect: str, query: str, language: str) -> RawExpr:
    """Rate how well a document matches: ``ts_rank``, or the number of matches on SQLite."""
    if dialect == "postgresql":
        score = f"ts_rank(body_words, {_words_query(language, 'score_query')}) AS score"
        return raw(score, {"score_query": query})
    words = {f"score_word_{i}": word for i, word in enumerate(query.split())}
    matches = " + ".join(
        f"(length(body_text) - length(replace(lower(body_text), lower(:{word}), ''))) "
        f"/ length(:{word})"
        for word in words
    )
    return raw(f"{matches} AS score", dict(words))


def vector_score(vector: Sequence[float], metric: str) -> RawExpr:
    """Turn pgvector's distance into a score that is higher for closer documents."""
    distance = f"(embedding {validate_vector_metric(metric)} CAST(:score_vector AS vector))"
    score = f"1 - {distance}" if metric == "cosine" else f"-{distance}"
    return raw(f"{score} AS score", {"score_vector": coerce_vector_literal(vector)})
