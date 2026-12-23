"""Built-in local and database search engines (Null, Memory, Database, PgVector)."""

from __future__ import annotations

import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Literal

from karu import date as karu_date
from karu._internal.json import decode_json, encode_json_str
from karu.search.types import (
    SearchError,
    SearchHit,
    SearchQuery,
    SearchResult,
    extract_document,
    flatten_searchable_text,
)

__all__ = [
    "DatabaseSearchEngine",
    "MemorySearchEngine",
    "NullSearchEngine",
    "PgVectorSearchEngine",
    "create_pgvector_documents_table",
    "create_search_documents_table",
    "pgvector_documents_migration",
    "search_documents_migration",
]

_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def _validate_table_name(table: str) -> str:
    if not isinstance(table, str) or not _SQL_IDENT_RE.fullmatch(table):
        raise ValueError(f"Invalid search table identifier: {table!r}.")
    return table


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


def _sort_key_value(val: Any) -> tuple[int, int, Any]:
    if val is None:
        return (1, 0, "")
    if isinstance(val, bool):
        return (0, 0, float(int(val)))
    if isinstance(val, (int, float)):
        return (0, 0, float(val))
    return (0, 1, str(val).lower())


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


async def create_search_documents_table(schema: Any, *, table: str = "search_documents") -> None:
    """Create the ``search_documents`` table for ``DatabaseSearchEngine``."""
    from karu.db.dialect import validate_identifier

    tbl = validate_identifier(table)
    if await schema.has_table(tbl):
        return

    def _bp(bp: Any) -> None:
        bp.string("index_name", 191)
        bp.string("doc_id", 191)
        bp.text("body_text")
        bp.text("payload_json")
        bp.timestamp_tz("updated_at")
        bp.primary("index_name", "doc_id")
        bp.index("index_name")

    await schema.create(tbl, _bp)


def search_documents_migration(
    *,
    name: str = "0000_create_search_documents_table",
    table: str = "search_documents",
) -> Any:
    """Return a forward-only ``Migration`` creating ``search_documents``."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)

    async def _up(schema: Any) -> None:
        await create_search_documents_table(schema, table=tbl)

    return Migration(name=name, up=_up)


class _SqlSearchEngineBase:
    """Shared SQL table-operation base for DatabaseSearchEngine and PgVectorSearchEngine."""

    def __init__(self, db_or_app: Any, *, table: str) -> None:
        self._db_or_app = db_or_app
        self._table = _validate_table_name(table)

    def _db(self) -> Any:
        return getattr(self._db_or_app, "db", self._db_or_app)

    async def delete(self, index: str, ids: Sequence[str]) -> None:
        id_list = [str(i) for i in ids]
        if not id_list:
            return
        await (
            self._db()
            .table(self._table)
            .where("index_name", index)
            .where_in("doc_id", id_list)
            .delete()
        )

    async def flush(self, index: str) -> None:
        await self._db().table(self._table).where("index_name", index).delete()


class DatabaseSearchEngine(_SqlSearchEngineBase):
    """SQL-backed search engine using ``Query.where_full_text`` (lazy ``karu.db`` import)."""

    def __init__(
        self,
        db_or_app: Any,
        *,
        table: str = "search_documents",
        language: str = "english",
    ) -> None:
        super().__init__(db_or_app, table=table)
        self._language = language

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        if not documents:
            return
        now = karu_date.now()
        rows: list[dict[str, Any]] = []
        for raw in documents:
            doc_id, doc = extract_document(raw)
            rows.append(
                {
                    "index_name": index,
                    "doc_id": doc_id,
                    "body_text": flatten_searchable_text(doc),
                    "payload_json": encode_json_str(doc),
                    "updated_at": now,
                }
            )
        await (
            self._db()
            .table(self._table)
            .upsert(
                rows,
                ("index_name", "doc_id"),
                ("body_text", "payload_json", "updated_at"),
            )
        )

    async def search(self, query: SearchQuery) -> SearchResult:
        q = self._db().table(self._table).where("index_name", query.index)
        if query.query.strip():
            q = q.where_full_text("body_text", query.query.strip(), language=self._language)

        if not query.filters and not query.facets and not query.order_by:
            total = await q.count()
            offset = (query.page - 1) * query.limit
            rows = await q.order_by("doc_id", "asc").limit(query.limit).offset(offset).get()
            hits = tuple(
                SearchHit(
                    id=str(row["doc_id"]),
                    document=dict(decode_json(str(row["payload_json"]))),
                )
                for row in rows
            )
            return SearchResult(hits=hits, total=total, page=query.page, per_page=query.limit)

        all_rows = await q.order_by("doc_id", "asc").get()
        matched: list[tuple[str, dict[str, Any], float | None]] = []
        for row in all_rows:
            doc = dict(decode_json(str(row["payload_json"])))
            if query.filters and not _matches_filters(doc, query.filters):
                continue
            matched.append((str(row["doc_id"]), doc, None))

        facets = _compute_facets([m[1] for m in matched], query.facets) if query.facets else {}
        ordered = _sort_scored_rows(matched, query.order_by, has_score=False)
        total = len(ordered)
        start = (query.page - 1) * query.limit
        page_rows = ordered[start : start + query.limit]
        hits = tuple(SearchHit(id=doc_id, document=doc) for doc_id, doc, _ in page_rows)
        return SearchResult(
            hits=hits,
            total=total,
            page=query.page,
            per_page=query.limit,
            facets=facets,
        )

    async def status(self) -> dict[str, Any]:
        db = self._db()
        return {
            "engine": "database",
            "healthy": True,
            "table": self._table,
            "dialect": db.dialect.name,
        }


async def create_pgvector_documents_table(
    schema: Any,
    *,
    table: str = "search_vectors",
    dimensions: int = 1536,
) -> None:
    """Create the pgvector-backed ``search_vectors`` table for ``PgVectorSearchEngine``."""
    from karu.db.dialect import validate_identifier

    tbl = validate_identifier(table)
    if await schema.has_table(tbl):
        return

    def _bp(bp: Any) -> None:
        bp.string("index_name", 191)
        bp.string("doc_id", 191)
        bp.text("body_text")
        bp.text("payload_json")
        bp.vector("embedding", dimensions)
        bp.timestamp_tz("updated_at")
        bp.primary("index_name", "doc_id")
        bp.index("index_name")

    await schema.create(tbl, _bp)


def pgvector_documents_migration(
    *,
    name: str = "0000_create_search_vectors_table",
    table: str = "search_vectors",
    dimensions: int = 1536,
) -> Any:
    """Return a forward-only ``Migration`` creating ``search_vectors``."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)

    async def _up(schema: Any) -> None:
        await create_pgvector_documents_table(schema, table=tbl, dimensions=dimensions)

    return Migration(name=name, up=_up)


type Embedder = Callable[[str], Awaitable[Sequence[float]]]


class PgVectorSearchEngine(_SqlSearchEngineBase):
    """PostgreSQL pgvector search engine using ``Query.order_by_vector_distance``."""

    def __init__(
        self,
        db_or_app: Any,
        *,
        table: str = "search_vectors",
        embedder: Embedder | None = None,
        metric: Literal["cosine", "l2", "inner_product"] = "cosine",
        vector_field: str = "embedding",
    ) -> None:
        super().__init__(db_or_app, table=table)
        self._embedder = embedder
        self._metric = metric
        self._vector_field = vector_field

    def build_search_query(
        self,
        query: SearchQuery,
        vector: Sequence[float],
        *,
        paginate: bool = True,
    ) -> Any:
        """Build the underlying ``karu.db.Query`` ordered by pgvector distance."""
        q = (
            self._db()
            .table(self._table)
            .where("index_name", query.index)
            .order_by_vector_distance("embedding", vector, metric=self._metric)
        )
        if paginate:
            offset = (query.page - 1) * query.limit
            q = q.limit(query.limit).offset(offset)
        return q

    async def upsert(self, index: str, documents: Sequence[Mapping[str, Any]]) -> None:
        if not documents:
            return
        from karu.db.types import Vector

        now = karu_date.now()
        rows: list[dict[str, Any]] = []
        for raw in documents:
            doc_id, doc = extract_document(raw)
            body_text = flatten_searchable_text(doc, exclude_keys=frozenset({self._vector_field}))
            raw_vec = doc.get(self._vector_field)
            if raw_vec is None:
                if self._embedder is None:
                    raise SearchError(
                        f"PgVectorSearchEngine.upsert requires {self._vector_field!r} on each "
                        "document or an embedder callback."
                    )
                raw_vec = await self._embedder(body_text)
            vec = Vector.parse(raw_vec)
            rows.append(
                {
                    "index_name": index,
                    "doc_id": doc_id,
                    "body_text": body_text,
                    "payload_json": encode_json_str(doc),
                    "embedding": vec.to_pg_literal(),
                    "updated_at": now,
                }
            )
        await (
            self._db()
            .table(self._table)
            .upsert(
                rows,
                ("index_name", "doc_id"),
                ("body_text", "payload_json", "embedding", "updated_at"),
            )
        )

    async def search(self, query: SearchQuery) -> SearchResult:
        vec: Sequence[float] | None = query.vector
        if vec is None:
            if self._embedder is None or not query.query.strip():
                raise SearchError(
                    "PgVectorSearchEngine.search requires query.vector or an embedder with query."
                )
            vec = await self._embedder(query.query.strip())

        if not query.filters and not query.facets and not query.order_by:
            total = await self._db().table(self._table).where("index_name", query.index).count()
            rows = await self.build_search_query(query, vec, paginate=True).get()
            hits = tuple(
                SearchHit(
                    id=str(row["doc_id"]), document=dict(decode_json(str(row["payload_json"])))
                )
                for row in rows
            )
            return SearchResult(hits=hits, total=total, page=query.page, per_page=query.limit)

        rows = await self.build_search_query(query, vec, paginate=False).get()
        matched: list[tuple[str, dict[str, Any], float | None]] = []
        for row in rows:
            doc = dict(decode_json(str(row["payload_json"])))
            if query.filters and not _matches_filters(doc, query.filters):
                continue
            matched.append((str(row["doc_id"]), doc, None))

        facets = (
            _compute_facets([doc for _, doc, _ in matched], query.facets) if query.facets else {}
        )
        ordered = (
            _sort_scored_rows(matched, query.order_by, has_score=False)
            if query.order_by
            else matched
        )
        total = len(ordered)
        start = (query.page - 1) * query.limit
        page_rows = ordered[start : start + query.limit]
        hits = tuple(SearchHit(id=doc_id, document=doc) for doc_id, doc, _ in page_rows)
        return SearchResult(
            hits=hits,
            total=total,
            page=query.page,
            per_page=query.limit,
            facets=facets,
        )

    async def status(self) -> dict[str, Any]:
        return {
            "engine": "pgvector",
            "healthy": True,
            "table": self._table,
            "metric": self._metric,
        }
