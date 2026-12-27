"""PostgreSQL pgvector search engine and search_vectors table migration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal

from karu.search.engines_db import SqlSearchEngine, create_documents_table
from karu.search.types import SearchError, SearchQuery, SearchResult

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
    language: str = "english",
) -> None:
    """Create the ``search_vectors`` table for ``PgVectorSearchEngine``.

    This enables the ``vector`` extension first if the database doesn't have it yet.
    """
    await create_documents_table(schema, table, language=language, dimensions=dimensions)


def pgvector_documents_migration(
    *,
    name: str = "0000_create_search_vectors_table",
    table: str = "search_vectors",
    dimensions: int = 1536,
    language: str = "english",
) -> Any:
    """Return a forward-only ``Migration`` creating ``search_vectors``."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)

    async def _up(schema: Any) -> None:
        await create_pgvector_documents_table(
            schema, table=tbl, dimensions=dimensions, language=language
        )

    return Migration(name=name, up=_up)


class PgVectorSearchEngine(SqlSearchEngine):
    """Similarity search on PostgreSQL with pgvector, closest documents first.

    A document brings its own embedding in ``vector_field``, or the ``embedder`` makes one from its
    text. Likewise for a query: without a ``vector`` its text is embedded, and with both a
    ``vector`` and text, documents must also match the text. Hits don't include the embedding.
    """

    def __init__(
        self,
        db_or_app: Any = None,
        *,
        table: str = "search_vectors",
        embedder: Embedder | None = None,
        metric: Literal["cosine", "l2", "inner_product"] = "cosine",
        vector_field: str = "embedding",
        language: str = "english",
    ) -> None:
        super().__init__(db_or_app, table=table, language=language, vector_field=vector_field)
        self._embedder = embedder
        self._metric = metric

    async def _extra_columns(self, doc: dict[str, Any], body_text: str) -> dict[str, Any]:
        from karu.db.types import Vector

        # Out of the document: it has its own column, and a copy in the JSON would be read for
        # every filter and every hit.
        embedding = doc.pop(self._vector_field, None)
        if embedding is None:
            if self._embedder is None:
                raise SearchError(
                    f"PgVectorSearchEngine.upsert requires {self._vector_field!r} on each "
                    "document or an embedder callback."
                )
            embedding = await self._embedder(body_text)
        return {"embedding": Vector.parse(embedding).to_pg_literal()}

    async def search(self, query: SearchQuery) -> SearchResult:
        from karu.search import _sql

        matches = self._documents(query.index)
        text = query.query.strip()
        vector: Sequence[float] | None = query.vector
        if vector is None:
            if not text:
                return await self._every_document(query, matches)
            if self._embedder is None:
                raise SearchError(
                    "PgVectorSearchEngine.search requires query.vector or an embedder."
                )
            vector = await self._embedder(text)
        elif text:
            matches = self._matching_text(matches, text)
        return await self._page(
            query,
            matches,
            score=_sql.vector_score(vector, self._metric),
            rank=lambda q: q.order_by_vector_distance("embedding", vector, metric=self._metric),
        )

    async def status(self) -> dict[str, Any]:
        return {"engine": "pgvector", "metric": self._metric, **await self._table_status()}
