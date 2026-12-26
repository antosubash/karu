"""Tests for karu.search engines, manager, query builder, fakes, and CLI."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import karu
from karu import App, Options, SecretStr
from karu.config.env import read_testing_env
from karu.config.models import DatabaseConfig
from karu.db import open_db
from karu.db.errors import DBError
from karu.schema import Schema
from karu.search import (
    DatabaseSearchEngine,
    MemorySearchEngine,
    NullSearchEngine,
    PgVectorSearchEngine,
    SearchManager,
    SearchQuery,
    create_pgvector_documents_table,
    create_search_documents_table,
    search_documents_migration,
)
from karu.testing import CommandTester, TestClient, fake_search
from karu.testing.contracts import contract_search_engine


@dataclass(slots=True)
class _Article:
    id: str
    title: str
    category: str

    @classmethod
    def searchable_as(cls) -> str:
        return "articles"

    def search_key(self) -> str:
        return self.id

    def to_searchable_array(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "category": self.category}

    @classmethod
    async def all_searchable(cls) -> list[_Article]:
        return [
            cls("1", "Karu Search Launch", "release"),
            cls("2", "Vector Search Guide", "guide"),
        ]


async def test_memory_search_engine_contract_and_vector_similarity() -> None:
    engine = MemorySearchEngine()
    await contract_search_engine(engine)

    await engine.upsert(
        "vecs",
        [
            {"id": "a", "title": "north", "embedding": [1.0, 0.0]},
            {"id": "b", "title": "east", "embedding": [0.0, 1.0]},
            {"id": "c", "title": "northeast", "embedding": [0.7, 0.7]},
        ],
    )
    res = await engine.search(SearchQuery(index="vecs", vector=(1.0, 0.0), limit=2))
    assert res.total == 3
    assert [h.id for h in res.hits] == ["a", "c"]
    assert res.hits[0].score is not None and res.hits[0].score > 0.99


async def test_null_search_engine() -> None:
    engine = NullSearchEngine()
    await engine.upsert("idx", [{"id": "1", "title": "hi"}])
    await engine.delete("idx", ["1"])
    await engine.flush("idx")
    res = await engine.search(SearchQuery(index="idx", query="hi"))
    assert res.total == 0 and res.hits == ()
    assert (await engine.status())["engine"] == "null"


async def test_database_search_engine_contract_sqlite(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'search.db'}")))
    try:
        await create_search_documents_table(Schema(db))
        engine = DatabaseSearchEngine(db)
        await contract_search_engine(engine)
        st = await engine.status()
        assert st["engine"] == "database"
        assert st["dialect"] == "sqlite"
    finally:
        await db.close()


@pytest.mark.integration
async def test_database_search_engine_contract_postgres(pg_schema_url: str) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(pg_schema_url)))
    try:
        await create_search_documents_table(Schema(db))
        engine = DatabaseSearchEngine(db)
        await contract_search_engine(engine)
        st = await engine.status()
        assert st["engine"] == "database"
        assert st["dialect"] == "postgresql"
    finally:
        await db.close()


@pytest.mark.integration
async def test_pgvector_search_engine_contract_postgres(pg_schema_url: str) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(pg_schema_url)))
    try:
        try:
            await db.exec("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        except DBError as exc:
            pytest.skip(f"pgvector extension unavailable on Postgres server: {exc}")
        await create_pgvector_documents_table(Schema(db), dimensions=3)
        engine = PgVectorSearchEngine(db, metric="cosine")
        await contract_search_engine(engine, vector_only=True)
    finally:
        await db.close()


async def test_manager_query_builder_sync_suppression_and_fake() -> None:
    app = App(
        Options(
            env=read_testing_env(),
            search_engine=MemorySearchEngine(),
            searchable_models=(_Article,),
        )
    )
    try:
        async with app.scope():
            a1 = _Article("1", "Async Python", "tech")
            a2 = _Article("2", "Rust Guide", "tech")
            assert await karu.search.index([a1, a2]) == 2

            res = (
                await app.search.query(_Article, "python")
                .where("category", "tech")
                .facets("category")
                .limit(10)
                .page(1)
                .get()
            )
            assert res.total == 1
            assert res.hits[0].id == "1"
            assert res.facets == {"category": {"tech": 1}}

            # Sync suppression in active UnitScope (both sync and async context managers)
            with karu.search.without_syncing_to_search():
                assert karu.search.is_syncing_disabled() is True
                assert await karu.search.index(_Article("3", "Skipped", "tech")) == 0
            assert karu.search.is_syncing_disabled() is False

            async with app.search.without_syncing_to_search():
                assert await karu.search.remove(a1) == 0
            assert (await karu.search.search(_Article)).total == 2

            await karu.search.remove(a1)
            assert (await karu.search.search(_Article)).total == 1
            await karu.search.flush(_Article)
            assert (await karu.search.search(_Article)).total == 0

        async with TestClient(app) as client:
            async with client.fake_search() as fake:
                async with app.scope():
                    await karu.search.index(_Article("10", "Fake Doc", "news"))
                    await karu.search.search(_Article, "fake")
                    await karu.search.remove(_Article("10", "Fake Doc", "news"))
                    await karu.search.flush(_Article)
                fake.assert_indexed(_Article, doc_id="10")
                fake.assert_searched(_Article, query="fake")
                fake.assert_deleted(_Article, doc_id="10")
                fake.assert_flushed(_Article)

            with fake_search(app) as fake2:
                async with app.scope():
                    await app.search.index({"id": "99", "title": "Direct"}, index="custom")
                fake2.assert_indexed("custom", doc_id="99")
    finally:
        await app.close()


async def test_search_cli_commands_and_registrar(tmp_path: Path) -> None:
    engine = MemorySearchEngine()
    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'cli.db'}"}),
            search_engine=engine,
            migrations=(search_documents_migration(),),
            register=lambda r: r.searchable(_Article),
        )
    )
    try:
        tester = CommandTester(app)

        status_res = await tester.run("search:status")
        assert status_res.exit_code == 0
        assert "memory" in status_res.output
        assert "articles" in status_res.output

        imp_res = await tester.run("search:import", "--chunk=1")
        assert imp_res.exit_code == 0
        assert "Imported 2 record(s)" in imp_res.output

        found = await app.search.search(_Article, "vector")
        assert found.total == 1 and found.hits[0].id == "2"

        flush_res = await tester.run("search:flush", "articles")
        assert flush_res.exit_code == 0
        assert (await app.search.search(_Article)).total == 0

        # Boundary / error paths on search:import
        bad_chunk_zero = await tester.run("search:import", "--chunk=0")
        assert bad_chunk_zero.exit_code == 2
        bad_chunk_str = await tester.run("search:import", "--chunk=abc")
        assert bad_chunk_str.exit_code == 2
        unknown_idx = await tester.run("search:import", "nonexistent")
        assert unknown_idx.exit_code == 1
    finally:
        await app.close()


async def test_memory_search_unicode_punctuation_and_heterogeneous_sort() -> None:
    engine = MemorySearchEngine()
    await engine.upsert(
        "docs",
        [
            {"id": "1", "title": "Café guide", "rank": 10},
            {"id": "2", "title": "日本語の検索", "rank": "free"},
            {"id": "3", "title": "Plain ASCII", "rank": None},
            {"id": "4", "title": "Second number", "rank": 2},
        ],
    )

    # Unicode queries match accurately
    res_cafe = await engine.search(SearchQuery(index="docs", query="café"))
    assert [h.id for h in res_cafe.hits] == ["1"]
    res_jp = await engine.search(SearchQuery(index="docs", query="日本語"))
    assert [h.id for h in res_jp.hits] == ["2"]

    # Punctuation-only non-empty query returns 0 hits, not all docs
    res_punct = await engine.search(SearchQuery(index="docs", query="!!!"))
    assert res_punct.total == 0 and res_punct.hits == ()

    # Heterogeneous sort types do not raise TypeError, and None sorts last in both asc and desc
    sorted_asc = await engine.search(SearchQuery(index="docs", order_by=(("rank", "asc"),)))
    assert [h.id for h in sorted_asc.hits] == ["4", "1", "2", "3"]
    sorted_desc = await engine.search(SearchQuery(index="docs", order_by=(("rank", "desc"),)))
    assert [h.id for h in sorted_desc.hits] == ["2", "1", "4", "3"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"index": "   "},
        {"index": "posts", "limit": 0},
        {"index": "posts", "page": 0},
        {"index": "posts", "order_by": (("title", "sideways"),)},
        {"index": "posts", "order_by": (("   ", "asc"),)},
        {"index": "posts", "vector": ()},
        {"index": "posts", "vector": (float("nan"),)},
        {"index": "posts", "vector": (float("inf"),)},
    ],
)
def test_search_query_validation_boundaries(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        SearchQuery(**kwargs)


@pytest.mark.parametrize(
    ("first", "second"),
    [("acme", "globex"), (1, True), (None, "acme"), ("acme", None), (["a"], ["a", "b"])],
)
@pytest.mark.parametrize("fake", [False, True], ids=["engine", "fake"])
async def test_a_second_condition_does_not_replace_the_first(
    first: Any, second: Any, fake: bool
) -> None:
    async with (
        TestClient(Options(search_engine=MemorySearchEngine())) as client,
        client.fake_search() if fake else contextlib.nullcontext(),
    ):
        query = client.app.search.query("docs").where("company", first)
        with pytest.raises(ValueError, match="another value of 'company'"):
            query.where("company", second)
        if second is not None:
            with pytest.raises(ValueError, match="another value of 'company'"):
                query.where_eq_if("company", second)
        assert query.where("company", first).to_query() == query.to_query()
        assert query.where("year", second).to_query().filters["company"] == first


@pytest.mark.parametrize(
    ("first", "again"),
    [
        (1, 1.0),
        (Decimal("2.50"), 2.5),
        (UUID(int=1), str(UUID(int=1))),
        ({"a": 1, "b": 2}, {"b": 2, "a": 1}),
    ],
)
def test_the_same_condition_again_changes_nothing(first: Any, again: Any) -> None:
    query = SearchManager(engine=MemorySearchEngine()).query("docs").where("field", first)
    assert query.where("field", again).to_query() == query.to_query()
