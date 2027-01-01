"""PostgreSQL pgvector search engine and search_vectors table migration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal

from karu.search.engines_db import SqlSearchEngine, create_documents_table
from karu.search.types import SearchError, SearchHit, SearchQuery, SearchResult

__all__ = [
    "BatchEmbedder",
    "Embedder",
    "PgVectorSearchEngine",
    "create_pgvector_documents_table",
    "pgvector_documents_migration",
]

type Embedder = Callable[[str], Awaitable[Sequence[float]]]
type BatchEmbedder = Callable[[Sequence[str]], Awaitable[Sequence[Sequence[float]]]]
type VectorMetric = Literal["cosine", "l2", "inner_product"]
type VectorIndexKind = Literal["none", "hnsw", "ivfflat"]

_VECTOR_INDEX_MAX_DIMENSIONS = 2000
_VECTOR_INDEX_OPS: dict[str, tuple[str, str]] = {
    "cosine": ("vector_cosine_ops", "<=>"),
    "l2": ("vector_l2_ops", "<->"),
    "inner_product": ("vector_ip_ops", "<#>"),
}


def _validate_vector_index_options(dimensions: int, index: str, metric: str) -> tuple[str, str]:
    if dimensions < 1:
        raise ValueError(f"dimensions must be >= 1, got {dimensions}.")
    if index not in ("none", "hnsw", "ivfflat"):
        raise ValueError(f"Unsupported vector index {index!r}; use 'none', 'hnsw', or 'ivfflat'.")
    if metric not in _VECTOR_INDEX_OPS:
        raise ValueError(
            f"Unsupported vector metric {metric!r}; use 'cosine', 'l2', or 'inner_product'."
        )
    if index in ("hnsw", "ivfflat") and dimensions > _VECTOR_INDEX_MAX_DIMENSIONS:
        raise ValueError(
            f"pgvector {index} index supports at most {_VECTOR_INDEX_MAX_DIMENSIONS} dimensions on "
            f"`vector` columns, got {dimensions}."
        )
    return _VECTOR_INDEX_OPS[metric]


async def create_pgvector_documents_table(
    schema: Any,
    *,
    table: str = "search_vectors",
    dimensions: int = 1536,
    language: str = "english",
    index: VectorIndexKind = "none",
    metric: VectorMetric = "cosine",
) -> None:
    """Create the ``search_vectors`` table for ``PgVectorSearchEngine``.

    Enables the ``vector`` extension if needed, and optionally creates an ``hnsw`` or ``ivfflat``
    index matching ``metric``.
    """
    from karu.db.dialect import validate_identifier

    tbl = validate_identifier(table)
    op_class, _ = _validate_vector_index_options(dimensions, index, metric)
    await create_documents_table(schema, tbl, language=language, dimensions=dimensions)
    if index != "none" and schema.db.dialect.name == "postgresql":
        await schema.db.exec(
            f'CREATE INDEX IF NOT EXISTS "{tbl}_embedding_{index}_index" '
            f'ON "{tbl}" USING {index} (embedding {op_class})'
        )


def pgvector_documents_migration(
    *,
    name: str = "0000_create_search_vectors_table",
    table: str = "search_vectors",
    dimensions: int = 1536,
    language: str = "english",
    index: VectorIndexKind = "none",
    metric: VectorMetric = "cosine",
) -> Any:
    """Return a forward-only ``Migration`` creating ``search_vectors``."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)
    _validate_vector_index_options(dimensions, index, metric)

    async def _up(schema: Any) -> None:
        await create_pgvector_documents_table(
            schema,
            table=tbl,
            dimensions=dimensions,
            language=language,
            index=index,
            metric=metric,
        )

    return Migration(name=name, up=_up)


class PgVectorSearchEngine(SqlSearchEngine):
    """Similarity and hybrid RRF search on PostgreSQL with pgvector, closest documents first.

    A document brings its own embedding in ``vector_field``, or ``embed_documents`` (batched) /
    ``embedder`` (per-document) makes one from its text. Likewise for a query: without a
    ``vector`` its text is embedded. In ``default`` mode, passing both ``vector`` and text filters
    to documents matching the text; in ``hybrid`` mode, pre-filtered full-text and vector ranks
    are fused via Reciprocal Rank Fusion (RRF). Hits don't include the embedding.
    """

    def __init__(
        self,
        db_or_app: Any = None,
        *,
        table: str = "search_vectors",
        embedder: Embedder | None = None,
        embed_documents: BatchEmbedder | None = None,
        metric: VectorMetric = "cosine",
        vector_field: str = "embedding",
        language: str = "english",
        dimensions: int | None = None,
    ) -> None:
        super().__init__(db_or_app, table=table, language=language, vector_field=vector_field)
        if metric not in _VECTOR_INDEX_OPS:
            raise ValueError(
                f"Unsupported vector metric {metric!r}; use 'cosine', 'l2', or 'inner_product'."
            )
        if dimensions is not None and dimensions < 1:
            raise ValueError(f"dimensions must be >= 1, got {dimensions}.")
        self._embedder = embedder
        self._embed_documents = embed_documents
        self._metric: VectorMetric = metric
        self._dimensions = dimensions

    def _check_dimensions(self, vector: Sequence[float]) -> Sequence[float]:
        if self._dimensions is not None and len(vector) != self._dimensions:
            raise SearchError(
                f"Expected embedding of dimension {self._dimensions}, got {len(vector)}."
            )
        return vector

    async def _extra_columns(self, doc: dict[str, Any], body_text: str) -> dict[str, Any]:
        from karu.db.types import Vector

        # Out of the document: it has its own column, and a copy in the JSON would be read for
        # every filter and every hit.
        embedding = doc.pop(self._vector_field, None)
        if embedding is None:
            if self._embed_documents is not None:
                batch = await self._embed_documents([body_text])
                if len(batch) != 1 or batch[0] is None:
                    raise SearchError(
                        f"embed_documents returned {len(batch)} embeddings for 1 document."
                    )
                embedding = batch[0]
            elif self._embedder is not None:
                embedding = await self._embedder(body_text)
            else:
                raise SearchError(
                    f"PgVectorSearchEngine.upsert requires {self._vector_field!r} on each "
                    "document or an embedder/embed_documents callback."
                )
        return {"embedding": Vector.parse(self._check_dimensions(embedding)).to_pg_literal()}

    async def _extra_columns_batch(
        self, items: Sequence[tuple[dict[str, Any], str]]
    ) -> list[dict[str, Any]]:
        from karu.db.types import Vector

        if self._embed_documents is None:
            return await super()._extra_columns_batch(items)

        embeddings: list[Sequence[float] | None] = []
        missing_indices: list[int] = []
        missing_texts: list[str] = []
        for idx, (doc, body_text) in enumerate(items):
            existing = doc.pop(self._vector_field, None)
            embeddings.append(existing)
            if existing is None:
                missing_indices.append(idx)
                missing_texts.append(body_text)

        if missing_texts:
            computed = await self._embed_documents(missing_texts)
            if len(computed) != len(missing_texts):
                raise SearchError(
                    f"embed_documents returned {len(computed)} embeddings "
                    f"for {len(missing_texts)} documents."
                )
            for idx, vec in zip(missing_indices, computed, strict=True):
                if vec is None:
                    raise SearchError("embed_documents returned None for a document embedding.")
                embeddings[idx] = vec

        results: list[dict[str, Any]] = []
        for vec in embeddings:
            if vec is None:
                raise SearchError("Missing embedding for document in PgVectorSearchEngine.upsert.")
            results.append({"embedding": Vector.parse(self._check_dimensions(vec)).to_pg_literal()})
        return results

    async def _resolve_query_vector(self, query: SearchQuery, text: str) -> Sequence[float]:
        vector: Sequence[float] | None = query.vector
        if vector is None:
            if self._embedder is None:
                raise SearchError(
                    "PgVectorSearchEngine.search requires query.vector or an embedder."
                )
            vector = await self._embedder(text)
        return self._check_dimensions(vector)

    def _build_hybrid_cte(
        self, query: SearchQuery, text: str, vector: Sequence[float]
    ) -> tuple[str, dict[str, Any]]:
        """Build pre-filtered PostgreSQL RRF CTEs (filtered, fts, vec, fused)."""
        from karu.db.types import Vector
        from karu.search import _sql

        _, distance_op = _VECTOR_INDEX_OPS[self._metric]
        params: dict[str, Any] = {
            "rrf_index": query.index,
            "rrf_query": text,
            "rrf_vector": Vector.parse(vector).to_pg_literal(),
            "rrf_k": float(query.rrf_k),
        }
        where_clauses = ["index_name = :rrf_index"]
        for position, (name, value) in enumerate(query.filters.items()):
            condition = _sql.field_filter("postgresql", name, value, position)
            where_clauses.append(f"({condition.sql})")
            params.update(condition.params)
        where_sql = " AND ".join(where_clauses)

        # Pre-filter in `filtered` CTE so tenant/ACL filters apply BEFORE top-K and RRF fusion.
        cte_sql = (
            f"WITH filtered AS (SELECT doc_id, payload_json, body_words, embedding "  # noqa: S608
            f'FROM "{self._table}" WHERE {where_sql}), '
            f"fts AS (SELECT doc_id, ROW_NUMBER() OVER ("
            f"ORDER BY ts_rank(body_words, plainto_tsquery('{self._language}', :rrf_query)) DESC, "
            f"doc_id ASC) AS r "
            f"FROM filtered WHERE body_words @@ plainto_tsquery('{self._language}', :rrf_query)), "
            f"vec AS (SELECT doc_id, ROW_NUMBER() OVER ("
            f"ORDER BY embedding {distance_op} CAST(:rrf_vector AS vector) ASC, doc_id ASC) AS r "
            f"FROM filtered WHERE embedding IS NOT NULL), "
            f"fused AS (SELECT COALESCE(fts.doc_id, vec.doc_id) AS doc_id, "
            f"(COALESCE(1.0 / (:rrf_k + fts.r), 0.0) + "
            f"COALESCE(1.0 / (:rrf_k + vec.r), 0.0)) AS score "
            f"FROM fts FULL OUTER JOIN vec ON fts.doc_id = vec.doc_id)"
        )
        return cte_sql, params

    def _build_hybrid_sql(
        self, query: SearchQuery, text: str, vector: Sequence[float]
    ) -> tuple[str, dict[str, Any]]:
        """Build a pre-filtered PostgreSQL RRF CTE query fusing FTS and vector rankings."""
        from karu.search import _sql

        cte_sql, base_params = self._build_hybrid_cte(query, text, vector)
        params = {
            **base_params,
            "rrf_limit": query.limit,
            "rrf_offset": (query.page - 1) * query.limit,
        }
        order_parts: list[str] = []
        if not query.order_by:
            order_parts.append("f.score DESC")
        else:
            for position, (name, direction) in enumerate(query.order_by):
                for expr, way in _sql.field_order("postgresql", name, direction, position):
                    way_sql = "DESC" if way == "desc" else "ASC"
                    order_parts.append(f"({expr.sql}) {way_sql}")
                    params.update(expr.params)
        order_parts.append("f.doc_id ASC")
        order_sql = ", ".join(order_parts)

        sql = (
            f"{cte_sql} "  # noqa: S608
            f"SELECT f.doc_id, d.payload_json, f.score, count(*) OVER () AS _total "
            f"FROM fused AS f JOIN filtered AS d ON d.doc_id = f.doc_id "
            f"ORDER BY {order_sql} LIMIT :rrf_limit OFFSET :rrf_offset"
        )
        return sql, params

    async def _search_hybrid(
        self, query: SearchQuery, text: str, vector: Sequence[float]
    ) -> SearchResult:
        from karu._internal.json import decode_json
        from karu.db.types import JSON
        from karu.search import _sql
        from karu.search.engines_memory import count_facet

        cte_sql, cte_params = self._build_hybrid_cte(query, text, vector)
        sql, params = self._build_hybrid_sql(query, text, vector)
        rows = await self._db().select(sql, params)
        offset = (query.page - 1) * query.limit
        if rows:
            total = int(rows[0]["_total"])
        elif offset == 0:
            total = 0
        else:
            count_sql = f"{cte_sql} SELECT count(*) AS _total FROM fused"  # noqa: S608
            count_rows = await self._db().select(count_sql, cte_params)
            total = int(count_rows[0]["_total"]) if count_rows else 0

        facets: dict[str, dict[str, int]] = {}
        for name in query.facets:
            val_col, cnt_col = _sql.facet_columns("postgresql", name)
            facet_params = {**cte_params, **val_col.params, **cnt_col.params}
            facet_sql = (
                f"{cte_sql} SELECT DISTINCT {val_col.sql}, {cnt_col.sql} "  # noqa: S608
                f"FROM fused AS f JOIN filtered AS d ON d.doc_id = f.doc_id"
            )
            values = await self._db().select(facet_sql, facet_params)
            facets[name] = count_facet(
                (decode_json(row["value"]), row["documents"])
                for row in values
                if row["value"] is not None
            )

        return SearchResult(
            hits=tuple(
                SearchHit(
                    id=row["doc_id"],
                    document=JSON.from_db_value(row["payload_json"]).value,
                    score=float(row["score"]),
                )
                for row in rows
            ),
            total=total,
            page=query.page,
            per_page=query.limit,
            facets=facets,
        )

    async def search(self, query: SearchQuery) -> SearchResult:
        from karu.search import _sql

        matches = self._documents(query.index)
        text = query.query.strip()
        if query.mode == "hybrid" and text:
            vector = await self._resolve_query_vector(query, text)
            return await self._search_hybrid(query, text, vector)

        vector_opt: Sequence[float] | None = query.vector
        if vector_opt is None:
            if not text:
                return await self._every_document(query, matches)
            vector_opt = await self._resolve_query_vector(query, text)
        else:
            vector_opt = self._check_dimensions(vector_opt)
            if text:
                matches = self._matching_text(matches, text)
        return await self._page(
            query,
            matches,
            score=_sql.vector_score(vector_opt, self._metric),
            rank=lambda q: q.order_by_vector_distance("embedding", vector_opt, metric=self._metric),
        )

    async def status(self) -> dict[str, Any]:
        return {"engine": "pgvector", "metric": self._metric, **await self._table_status()}
