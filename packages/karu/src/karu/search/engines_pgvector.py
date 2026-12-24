"""PostgreSQL pgvector search engine and search_vectors table migration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Literal

from karu import dates as karu_date
from karu._internal.json import decode_json, encode_json_str
from karu.search.engines_db import _SqlSearchEngineBase
from karu.search.engines_memory import _compute_facets, _matches_filters, _sort_scored_rows
from karu.search.types import (
    SearchError,
    SearchHit,
    SearchQuery,
    SearchResult,
    extract_document,
    flatten_searchable_text,
)

__all__ = [
    "Embedder",
    "PgVectorSearchEngine",
    "create_pgvector_documents_table",
    "pgvector_documents_migration",
]

type Embedder = Callable[[str], Awaitable[Sequence[float]]]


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
