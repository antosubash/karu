"""In-memory and no-op search engines plus the filtering, faceting and sorting they use."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

from karu._internal.strings import lower_text
from karu.search.types import (
    SearchHit,
    SearchQuery,
    SearchResult,
    extract_document,
    flatten_searchable_text,
    to_json_document,
)

__all__ = [
    "MemorySearchEngine",
    "NullSearchEngine",
]

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def _same(actual: Any, expected: Any) -> bool:
    """Compare JSON values, where ``true`` is not ``1``."""
    return isinstance(actual, bool) == isinstance(expected, bool) and actual == expected


def _matches_filters(doc: Mapping[str, Any], filters: Mapping[str, Any]) -> bool:
    for key, expected in filters.items():
        actual = doc.get(key)
        if isinstance(actual, list) and not isinstance(expected, (list, dict)):
            if not any(_same(item, expected) for item in actual):
                return False
        elif not _same(actual, expected):
            return False
    return True


def count_facet(values: Iterable[tuple[Any, int]]) -> dict[str, int]:
    """Total ``(field value, documents)`` pairs per bucket, counting each item of a list."""
    counts: dict[str, int] = {}
    for value, documents in values:
        for item in value if isinstance(value, list) else (value,):
            if item is not None:
                counts[str(item)] = counts.get(str(item), 0) + documents
    return counts


def _sort_key_value(val: Any) -> tuple[int, Any]:
    if isinstance(val, (int, float)):
        return (0, val)
    return (1, lower_text(str(val)))


def _sort_scored_rows(
    rows: list[tuple[str, dict[str, Any], float | None]],
    order_by: tuple[tuple[str, Literal["asc", "desc"]], ...],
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
    return sorted(rows, key=lambda r: (-(r[2] or 0.0), r[0]))


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float | None:
    if len(a) != len(b) or not a or None in b:
        return None
    norms = math.hypot(*a) * math.hypot(*b)
    return math.sumprod(a, b) / norms if norms else 0.0


def _text_score(text: str, tokens: list[str]) -> float | None:
    words = _TOKEN_RE.findall(text)
    score = 0.0
    for tok in tokens:
        exact_hits = words.count(tok)
        substr_hits = text.count(tok)
        if substr_hits == 0:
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
        self._indexes: dict[str, dict[str, tuple[dict[str, Any], str]]] = {}
        self._vector_field = vector_field

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        bucket = self._indexes.setdefault(index, {})
        for raw in documents:
            doc = extract_document(raw)
            text = flatten_searchable_text(doc, vector_field=self._vector_field)
            bucket[doc["id"]] = (to_json_document(doc), lower_text(text))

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
        tokens = _TOKEN_RE.findall(lower_text(raw_text)) if raw_text else []
        if query.mode == "hybrid" and query.vector is not None:
            matched = self._hybrid_match(bucket, query, tokens, query.vector)
        elif raw_text and not tokens:
            return SearchResult(hits=(), total=0, page=query.page, per_page=query.limit)
        else:
            matched = []
            for doc_id, (doc, text) in bucket.items():
                if not _matches_filters(doc, query.filters):
                    continue
                score: float | None = None
                if tokens:
                    text_s = _text_score(text, tokens)
                    if text_s is None:
                        continue
                    score = text_s
                if query.vector is not None:
                    raw_vec = doc.get(self._vector_field)
                    if not isinstance(raw_vec, list):
                        continue
                    cos = _cosine_similarity(query.vector, raw_vec)
                    if cos is None:
                        continue
                    score = cos if score is None else score + cos
                matched.append((doc_id, doc, score))

        facets = {
            name: count_facet((doc.get(name), 1) for _, doc, _ in matched) for name in query.facets
        }
        ordered = _sort_scored_rows(matched, query.order_by)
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

    def _hybrid_match(
        self,
        bucket: Mapping[str, tuple[dict[str, Any], str]],
        query: SearchQuery,
        tokens: list[str],
        vector: tuple[float, ...],
    ) -> list[tuple[str, dict[str, Any], float | None]]:
        """Pre-filter by ``query.filters``, then fuse lexical and vector ranks with RRF."""
        fts_scored: list[tuple[str, float]] = []
        vec_scored: list[tuple[str, float]] = []
        docs: dict[str, dict[str, Any]] = {}
        for doc_id, (doc, text) in bucket.items():
            if not _matches_filters(doc, query.filters):
                continue
            if tokens:
                text_s = _text_score(text, tokens)
                if text_s is not None:
                    fts_scored.append((doc_id, text_s))
                    docs[doc_id] = doc
            raw_vec = doc.get(self._vector_field)
            if isinstance(raw_vec, list):
                cos = _cosine_similarity(vector, raw_vec)
                if cos is not None:
                    vec_scored.append((doc_id, cos))
                    docs[doc_id] = doc

        fts_scored.sort(key=lambda item: (-item[1], item[0]))
        vec_scored.sort(key=lambda item: (-item[1], item[0]))
        fts_rank = {doc_id: rank for rank, (doc_id, _) in enumerate(fts_scored, start=1)}
        vec_rank = {doc_id: rank for rank, (doc_id, _) in enumerate(vec_scored, start=1)}
        k = float(query.rrf_k)
        fused: list[tuple[str, dict[str, Any], float | None]] = []
        for doc_id, doc in docs.items():
            score = 0.0
            if doc_id in fts_rank:
                score += 1.0 / (k + fts_rank[doc_id])
            if doc_id in vec_rank:
                score += 1.0 / (k + vec_rank[doc_id])
            fused.append((doc_id, doc, score))
        return fused

    async def status(self) -> dict[str, Any]:
        return {
            "engine": "memory",
            "healthy": True,
            "indexes": {name: len(docs) for name, docs in self._indexes.items()},
        }
