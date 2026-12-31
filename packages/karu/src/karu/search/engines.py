"""Built-in local and database search engines (Null, Memory, Database, PgVector)."""

from __future__ import annotations

from karu.search.engines_db import (
    DatabaseSearchEngine,
    create_search_documents_table,
    search_documents_migration,
)
from karu.search.engines_memory import MemorySearchEngine, NullSearchEngine
from karu.search.engines_pgvector import (
    BatchEmbedder,
    Embedder,
    PgVectorSearchEngine,
    create_pgvector_documents_table,
    pgvector_documents_migration,
)

__all__ = [
    "BatchEmbedder",
    "DatabaseSearchEngine",
    "Embedder",
    "MemorySearchEngine",
    "NullSearchEngine",
    "PgVectorSearchEngine",
    "create_pgvector_documents_table",
    "create_search_documents_table",
    "pgvector_documents_migration",
    "search_documents_migration",
]
