"""Unified model and engine search for Karu."""

from __future__ import annotations

from karu.search.commands import SearchFlushCommand, SearchImportCommand, SearchStatusCommand
from karu.search.engines import (
    BatchEmbedder,
    DatabaseSearchEngine,
    Embedder,
    MemorySearchEngine,
    NullSearchEngine,
    PgVectorSearchEngine,
    create_pgvector_documents_table,
    create_search_documents_table,
    pgvector_documents_migration,
    search_documents_migration,
)
from karu.search.manager import (
    SearchManager,
    SearchQueryBuilder,
    flush,
    index,
    is_syncing_disabled,
    query,
    remove,
    search,
    without_syncing_to_search,
)
from karu.search.sync import SearchResyncJob, SearchSyncJob
from karu.search.types import (
    Searchable,
    SearchEngine,
    SearchError,
    SearchHit,
    SearchQuery,
    SearchResult,
    to_json_document,
)

__all__ = [
    "BatchEmbedder",
    "DatabaseSearchEngine",
    "Embedder",
    "MemorySearchEngine",
    "NullSearchEngine",
    "PgVectorSearchEngine",
    "SearchEngine",
    "SearchError",
    "SearchFlushCommand",
    "SearchHit",
    "SearchImportCommand",
    "SearchManager",
    "SearchQuery",
    "SearchQueryBuilder",
    "SearchResult",
    "SearchResyncJob",
    "SearchStatusCommand",
    "SearchSyncJob",
    "Searchable",
    "create_pgvector_documents_table",
    "create_search_documents_table",
    "flush",
    "index",
    "is_syncing_disabled",
    "pgvector_documents_migration",
    "query",
    "remove",
    "search",
    "search_documents_migration",
    "to_json_document",
    "without_syncing_to_search",
]
