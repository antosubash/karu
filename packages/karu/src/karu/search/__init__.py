"""Unified model and engine search for Karu."""

from __future__ import annotations

from karu.search.commands import SearchFlushCommand, SearchImportCommand, SearchStatusCommand
from karu.search.engines import (
    DatabaseSearchEngine,
    MemorySearchEngine,
    NullSearchEngine,
    PgVectorSearchEngine,
    create_pgvector_documents_table,
    create_search_documents_table,
    pgvector_documents_migration,
    search_documents_migration,
)
from karu.search.http_engines import MeilisearchEngine, TurbopufferEngine, TypesenseEngine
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
from karu.search.sync import SearchSyncJob
from karu.search.types import (
    Searchable,
    SearchEngine,
    SearchError,
    SearchHit,
    SearchQuery,
    SearchResult,
)

__all__ = [
    "DatabaseSearchEngine",
    "MeilisearchEngine",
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
    "SearchStatusCommand",
    "SearchSyncJob",
    "Searchable",
    "TurbopufferEngine",
    "TypesenseEngine",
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
    "without_syncing_to_search",
]
