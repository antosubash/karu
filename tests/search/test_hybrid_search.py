"""Hybrid RRF search, batch embeddings, vector index validation, and tenant pre-filtering."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from karu import App, Options, ai
from karu.config.env import read_testing_env
from karu.search import (
    MemorySearchEngine,
    PgVectorSearchEngine,
    SearchError,
    SearchManager,
    SearchQuery,
    pgvector_documents_migration,
)
from karu.testing import TestClient


class _FakeTable:
    def __init__(self) -> None:
        self.upserts: list[list[dict[str, Any]]] = []

    def where(self, *args: Any, **kwargs: Any) -> _FakeTable:
        del args, kwargs
        return self

    async def upsert(
        self,
        rows: list[dict[str, Any]],
        key: tuple[str, ...],
        changed: list[str],
    ) -> None:
        del key, changed
        self.upserts.append(rows)


class _FakeDB:
    def __init__(self) -> None:
        self.tables: dict[str, _FakeTable] = {}
        self.dialect = type("_Dialect", (), {"name": "postgresql"})()
        self.selects: list[tuple[str, dict[str, Any]]] = []

    def table(self, name: str) -> _FakeTable:
        return self.tables.setdefault(name, _FakeTable())

    async def select(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        self.selects.append((sql, params))
        return [
            {
                "doc_id": "d1",
                "payload_json": {"id": "d1", "title": "alpha", "tenant_id": 7},
                "score": 0.032,
                "_total": 1,
            }
        ]


async def test_memory_hybrid_rrf_fuses_union_with_pre_filtering() -> None:
    engine = MemorySearchEngine()
    await engine.upsert(
        "docs",
        [
            {"id": "both", "tenant_id": 1, "title": "async python", "embedding": [1.0, 0.0]},
            {"id": "fts_only", "tenant_id": 1, "title": "async python", "embedding": [0.0, 1.0]},
            {"id": "vec_only", "tenant_id": 1, "title": "rust systems", "embedding": [0.99, 0.01]},
            {
                "id": "other_tenant",
                "tenant_id": 2,
                "title": "async python",
                "embedding": [1.0, 0.0],
            },
        ],
    )
    manager = SearchManager(engine=engine)
    result = await (
        manager.query("docs", "async python")
        .where("tenant_id", 1)
        .vector([1.0, 0.0])
        .hybrid(rrf_k=60)
        .get()
    )
    ids = [hit.id for hit in result.hits]
    # Tenant 2 must be pre-filtered out before RRF fusion.
    assert "other_tenant" not in ids
    # Union includes both lexical-only and vector-only matches, with the dual match ranked first.
    assert ids[0] == "both"
    assert set(ids) == {"both", "fts_only", "vec_only"}
    assert result.total == 3


def test_search_query_validates_mode_and_rrf_k() -> None:
    bad_mode: Any = "bad"
    with pytest.raises(ValueError, match=r"SearchQuery\.mode"):
        SearchQuery("docs", mode=bad_mode)
    with pytest.raises(ValueError, match=r"SearchQuery\.rrf_k"):
        SearchQuery("docs", mode="hybrid", rrf_k=0)


async def test_pgvector_batch_embedder_batches_upsert_in_single_call() -> None:
    calls: list[list[str]] = []

    async def _batch(texts: Sequence[str]) -> list[list[float]]:
        calls.append(list(texts))
        return [[float(i + 1), 0.5] for i in range(len(texts))]

    db = _FakeDB()
    engine = PgVectorSearchEngine(db, embed_documents=_batch, dimensions=2)
    await engine.upsert(
        "docs",
        [
            {"id": "1", "title": "first"},
            {"id": "2", "title": "second", "embedding": [9.0, 9.0]},
            {"id": "3", "title": "third"},
        ],
    )
    # Only one batch call for the 2 documents missing embeddings (doc 2 kept its own vector).
    assert len(calls) == 1
    assert len(calls[0]) == 2
    rows = db.tables["search_vectors"].upserts[0]
    assert [row["doc_id"] for row in rows] == ["1", "2", "3"]
    assert rows[1]["embedding"] == "[9.0,9.0]"


async def test_pgvector_dimension_mismatch_fails_fast() -> None:
    db = _FakeDB()
    engine = PgVectorSearchEngine(db, dimensions=3)
    with pytest.raises(SearchError, match="dimension 3, got 2"):
        await engine.upsert("docs", [{"id": "1", "title": "bad", "embedding": [1.0, 2.0]}])
    with pytest.raises(SearchError, match="dimension 3, got 2"):
        await engine.search(SearchQuery("docs", vector=(1.0, 2.0)))


def test_pgvector_migration_validates_index_and_hnsw_dimension_cap() -> None:
    pgvector_documents_migration(dimensions=1536, index="hnsw", metric="cosine")
    pgvector_documents_migration(dimensions=1536, index="ivfflat", metric="l2")
    with pytest.raises(ValueError, match="2000 dimensions"):
        pgvector_documents_migration(dimensions=3072, index="hnsw")
    with pytest.raises(ValueError, match="2000 dimensions"):
        pgvector_documents_migration(dimensions=3072, index="ivfflat")
    bad_index: Any = "btree"
    bad_metric: Any = "manhattan"
    with pytest.raises(ValueError, match="Unsupported vector index"):
        pgvector_documents_migration(index=bad_index)
    with pytest.raises(ValueError, match="Unsupported vector metric"):
        pgvector_documents_migration(metric=bad_metric)


async def test_memory_hybrid_punctuation_only_query_keeps_vector_hits() -> None:
    engine = MemorySearchEngine()
    await engine.upsert("docs", [{"id": "v1", "title": "python", "embedding": [1.0, 0.0]}])
    result = await engine.search(SearchQuery("docs", "???", vector=(1.0, 0.0), mode="hybrid"))
    assert [hit.id for hit in result.hits] == ["v1"]
    assert result.total == 1


async def test_pgvector_hybrid_sql_applies_filters_in_prefilter_cte() -> None:
    db = _FakeDB()
    engine = PgVectorSearchEngine(db, dimensions=2)
    result = await engine.search(
        SearchQuery(
            "docs",
            "async python",
            filters={"tenant_id": 7},
            vector=(1.0, 0.0),
            mode="hybrid",
            rrf_k=40,
        )
    )
    assert len(result.hits) == 1
    assert result.hits[0].id == "d1"
    sql, params = db.selects[0]
    assert "WITH filtered AS (" in sql
    assert "filter_name_0" in params
    assert params["filter_name_0"] == "tenant_id"
    assert params["rrf_k"] == 40.0
    assert "FULL OUTER JOIN vec" in sql


async def test_pgvector_hybrid_out_of_range_page_and_fused_facets() -> None:
    class _PagedFakeDB(_FakeDB):
        async def select(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
            self.selects.append((sql, params))
            if "SELECT count(*) AS _total FROM fused" in sql:
                return [{"_total": 3}]
            if "SELECT DISTINCT" in sql:
                return [{"value": '"python"', "documents": 2}]
            return []  # out-of-range page

    db = _PagedFakeDB()
    engine = PgVectorSearchEngine(db, dimensions=2)
    result = await engine.search(
        SearchQuery(
            "docs",
            "async python",
            vector=(1.0, 0.0),
            mode="hybrid",
            limit=2,
            page=3,
            facets=("category",),
        )
    )
    assert result.hits == ()
    assert result.total == 3
    assert result.facets == {"category": {"python": 2}}
    assert any(
        "FROM fused AS f JOIN filtered AS d" in sql and "SELECT DISTINCT" in sql
        for sql, _ in db.selects
    )


async def test_ai_batch_embedder_integrates_with_pgvector_and_fake_ai() -> None:
    app = App(Options(env=read_testing_env()))
    db = _FakeDB()
    engine = PgVectorSearchEngine(
        db,
        embedder=ai.embedder(),
        embed_documents=ai.batch_embedder(),
        dimensions=8,
    )
    async with TestClient(app) as client:
        with client.fake_ai(embedding_dimensions=8) as fake:
            async with client.scope():
                await engine.upsert(
                    "docs",
                    [{"id": "a", "title": "one"}, {"id": "b", "title": "two"}],
                )
            fake.assert_embedded(input_type="document", times=1)
            assert len(fake.embeddings[0].inputs) == 2
