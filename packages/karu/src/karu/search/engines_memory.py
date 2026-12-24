"""In-memory and no-op search engines plus shared local filtering, faceting, and sorting."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, Literal

from karu._internal.strings import validate_sql_identifier
from karu.search.types import (
    SearchHit,
    SearchQuery,
    SearchResult,
    extract_document,
    flatten_searchable_text,
)

__all__ = [
    "MemorySearchEngine",
    "NullSearchEngine",
]

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def _validate_table_name(table: str) -> str:
    return validate_sql_identifier(table, label="search table identifier")


def _matches_filters(doc: Mapping[str, Any], filters: Mapping[str, Any]) -> bool:
    for key, expected in filters.items():
        actual = doc.get(key)
        if isinstance(actual, (list, tuple)) and not isinstance(expected, (list, tuple)):
            if expected not in actual:
                return False
        elif actual != expected:
            return False
    return True


def _compute_facets(
    docs: Sequence[Mapping[str, Any]],
    facet_fields: tuple[str, ...],
) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for field_name in facet_fields:
        counts: dict[str, int] = {}
        for doc in docs:
            val = doc.get(field_name)
            if val is None:
                continue
            values = val if isinstance(val, (list, tuple)) else (val,)
            for item in values:
                if item is None:
                    continue
                bucket = str(item)
                counts[bucket] = counts.get(bucket, 0) + 1
        out[field_name] = counts
    return out


def _sort_key_value(val: Any) -> tuple[int, Any]:
    if isinstance(val, bool):
        return (0, float(int(val)))
    if isinstance(val, (int, float, Decimal)):
        return (0, float(val))
    return (1, str(val).lower())


def _sort_scored_rows(
    rows: list[tuple[str, dict[str, Any], float | None]],
    order_by: tuple[tuple[str, Literal["asc", "desc"]], ...],
    *,
    has_score: bool,
) -> list[tuple[str, dict[str, Any], float | None]]:
    if order_by:
        result = list(rows)
        result.sort(key=lambda r: r[0])
        for field_name, direction in reversed(order_by):
            reverse = direction == "desc"
            non_null = [r for r in result if r[1].get(field_name) is not None]
            nulls = [r for r in result if r[1].get(field_name) is None]
            non_null.sort(key=lambda r, f=field_name: _sort_key_value(r[1].get(f)), reverse=reverse)
            result = non_null + nulls
        return result
    if has_score:
        return sorted(
            rows,
            key=lambda r: (-(r[2] if r[2] is not None else 0.0), r[0]),
        )
    return sorted(rows, key=lambda r: r[0])


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float | None:
    if len(a) != len(b) or not a:
        return None
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b, strict=True):
        fx, fy = float(x), float(y)
        if not (math.isfinite(fx) and math.isfinite(fy)):
            return None
        dot += fx * fy
        norm_a += fx * fx
        norm_b += fy * fy
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    if denom == 0.0:
        return 0.0
    return dot / denom


def _text_score(doc: Mapping[str, Any], tokens: list[str], vector_field: str) -> float | None:
    if not tokens:
        return None
    text = flatten_searchable_text(doc, exclude_keys=frozenset({vector_field, "vector"})).lower()
    words = _TOKEN_RE.findall(text)
    score = 0.0
    for tok in tokens:
        exact_hits = words.count(tok)
        substr_hits = text.count(tok)
        if exact_hits == 0 and substr_hits == 0:
            return None
        score += (exact_hits * 2.0) + float(substr_hits)
    return score


class NullSearchEngine:
    """No-op search engine discarding writes and returning empty search results."""

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        del index, documents

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        del index, ids

    async def flush(self, index: str) -> None:
        del index

    async def search(self, query: SearchQuery) -> SearchResult:
        return SearchResult(hits=(), total=0, page=query.page, per_page=query.limit)

    async def status(self) -> dict[str, Any]:
        return {"engine": "null", "healthy": True}


class MemorySearchEngine:
    """Pure-stdlib per-instance in-memory search engine with FTS, facets, and cosine vectors."""

    def __init__(self, *, vector_field: str = "embedding") -> None:
        self._indexes: dict[str, dict[str, dict[str, Any]]] = {}
        self._vector_field = vector_field

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        bucket = self._indexes.setdefault(index, {})
        for raw in documents:
            doc_id, doc = extract_document(raw)
            bucket[doc_id] = doc

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        bucket = self._indexes.get(index)
        if not bucket:
            return
        for doc_id in ids:
            bucket.pop(str(doc_id), None)

    async def flush(self, index: str) -> None:
        self._indexes.pop(index, None)

    async def search(self, query: SearchQuery) -> SearchResult:
        bucket = self._indexes.get(query.index, {})
        raw_text = query.query.strip()
        tokens = _TOKEN_RE.findall(raw_text.lower()) if raw_text else []
        if raw_text and not tokens:
            return SearchResult(hits=(), total=0, page=query.page, per_page=query.limit)
        matched: list[tuple[str, dict[str, Any], float | None]] = []

        for doc_id, doc in bucket.items():
            if query.filters and not _matches_filters(doc, query.filters):
                continue
            score: float | None = None
            if tokens:
                text_s = _text_score(doc, tokens, self._vector_field)
                if text_s is None:
                    continue
                score = text_s
            if query.vector is not None:
                raw_vec = doc.get(self._vector_field)
                if not isinstance(raw_vec, Sequence) or isinstance(raw_vec, (str, bytes)):
                    continue
                cos = _cosine_similarity(query.vector, raw_vec)
                if cos is None:
                    continue
                score = cos if score is None else score + cos
            matched.append((doc_id, doc, score))

        facets = _compute_facets([m[1] for m in matched], query.facets) if query.facets else {}
        ordered = _sort_scored_rows(
            matched,
            query.order_by,
            has_score=bool(tokens or query.vector is not None),
        )
        total = len(ordered)
        start = (query.page - 1) * query.limit
        page_rows = ordered[start : start + query.limit]
        hits = tuple(
            SearchHit(id=doc_id, document=dict(doc), score=sc) for doc_id, doc, sc in page_rows
        )
        return SearchResult(
            hits=hits,
            total=total,
            page=query.page,
            per_page=query.limit,
            facets=facets,
        )

    async def status(self) -> dict[str, Any]:
        return {
            "engine": "memory",
            "healthy": True,
            "indexes": {name: len(docs) for name, docs in self._indexes.items()},
        }
