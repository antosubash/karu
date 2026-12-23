"""Tests for karu.search engines, manager, query builder, HTTP engines, fakes, and CLI."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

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
    MeilisearchEngine,
    MemorySearchEngine,
    NullSearchEngine,
    PgVectorSearchEngine,
    SearchError,
    SearchQuery,
    TurbopufferEngine,
    TypesenseEngine,
    create_pgvector_documents_table,
    create_search_documents_table,
    search_documents_migration,
)
from karu.testing import CommandTester, HttpFake, TestClient, fake_search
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


async def test_meilisearch_engine_via_http_fake() -> None:
    with pytest.raises(ValueError, match="https://"):
        MeilisearchEngine("http://localhost:7700")

    engine = MeilisearchEngine(
        "https://meili.example.test",
        api_key=SecretStr("meili-secret-key"),
    )
    assert "meili-secret-key" not in repr(engine)

    with HttpFake() as fake:
        fake.fake(
            "https://meili.example.test/indexes/posts/documents/delete-batch",
            HttpFake.response({"taskUid": 2}),
        )
        fake.fake(
            "https://meili.example.test/indexes/posts/documents",
            HttpFake.response({"taskUid": 1}),
        )
        fake.fake(
            "https://meili.example.test/indexes/posts/search",
            HttpFake.response(
                {
                    "hits": [{"id": "1", "title": "Hello", "_rankingScore": 0.95}],
                    "estimatedTotalHits": 1,
                    "facetDistribution": {"tag": {"news": 1}},
                }
            ),
        )
        fake.fake(
            "https://meili.example.test/health",
            HttpFake.response({"status": "available"}),
        )

        await engine.upsert("posts", [{"id": "1", "title": "Hello"}])
        res = await engine.search(
            SearchQuery(
                index="posts",
                query="hello",
                filters={"tag": "news"},
                order_by=(("views", "desc"),),
                facets=("tag",),
            )
        )
        assert res.total == 1
        assert res.hits[0].id == "1"
        assert res.hits[0].score == pytest.approx(0.95)
        assert res.facets == {"tag": {"news": 1}}

        await engine.delete("posts", ["1"])
        await engine.flush("posts")
        st = await engine.status()
        assert st["healthy"] is True

        reqs = [req for req, _ in fake.recorded()]
        assert len(reqs) == 5
        assert reqs[0].headers.get("authorization") == "Bearer meili-secret-key"
        assert karu.json.loads(reqs[1].content) == {
            "q": "hello",
            "limit": 20,
            "offset": 0,
            "filter": ['tag = "news"'],
            "sort": ["views:desc"],
            "facets": ["tag"],
        }

    with HttpFake() as fake:
        fake.fake(
            "https://meili.example.test/indexes/posts/search",
            HttpFake.response("err", status=500),
        )
        with pytest.raises(SearchError, match="HTTP 500"):
            await engine.search(SearchQuery(index="posts", query="boom"))


async def test_typesense_engine_via_http_fake() -> None:
    engine = TypesenseEngine("https://ts.example.test", api_key=SecretStr("ts-secret"))
    assert "ts-secret" not in repr(engine)

    with HttpFake() as fake:
        fake.fake(
            "https://ts.example.test/collections/books/documents/import*",
            HttpFake.response('{"success":true}', status=200),
        )
        fake.fake(
            "https://ts.example.test/collections/books/documents/search*",
            HttpFake.response(
                {
                    "found": 1,
                    "hits": [{"document": {"id": "7", "title": "Dune"}, "text_match": 42}],
                    "facet_counts": [
                        {"field_name": "genre", "counts": [{"value": "scifi", "count": 1}]}
                    ],
                }
            ),
        )
        fake.fake(
            "https://ts.example.test/collections/books/documents*",
            HttpFake.response({"num_deleted": 1}),
        )
        fake.fake("https://ts.example.test/health", HttpFake.response({"ok": True}))

        await engine.upsert("books", [{"id": "7", "title": "Dune"}])
        res = await engine.search(
            SearchQuery(
                index="books",
                query="dune",
                filters={"genre": "scifi"},
                order_by=(("year", "asc"),),
                facets=("genre",),
            )
        )
        assert res.total == 1
        assert res.hits[0].id == "7"
        assert res.hits[0].score == 42.0
        assert res.facets == {"genre": {"scifi": 1}}

        await engine.delete("books", ["7"])
        await engine.flush("books")
        assert (await engine.status())["healthy"] is True

        reqs = [req for req, _ in fake.recorded()]
        assert reqs[0].headers.get("x-typesense-api-key") == "ts-secret"
        assert "filter_by=" in str(reqs[1].url)


async def test_turbopuffer_engine_via_http_fake() -> None:
    engine = TurbopufferEngine(api_key=SecretStr("tpuf-secret"), region="gcp-us-central1")
    assert "tpuf-secret" not in repr(engine)
    assert engine.endpoint == "https://gcp-us-central1.turbopuffer.com"

    with HttpFake() as fake:
        fake.fake(
            "https://gcp-us-central1.turbopuffer.com/v2/namespaces/docs/query",
            HttpFake.response({"rows": [{"id": "d1", "title": "Karu", "$dist": 0.12}]}),
        )
        fake.fake(
            "https://gcp-us-central1.turbopuffer.com/v2/namespaces/docs",
            HttpFake.response({"status": "OK"}),
        )

        await engine.upsert("docs", [{"id": "d1", "title": "Karu", "vector": [1.0, 0.0]}])
        res = await engine.search(
            SearchQuery(index="docs", vector=(1.0, 0.0), filters={"lang": "en"}, limit=5)
        )
        assert res.total == 1
        assert res.hits[0].id == "d1"
        assert res.hits[0].score == pytest.approx(0.12)
        assert "$dist" not in res.hits[0].document

        await engine.delete("docs", ["d1"])
        await engine.flush("docs")
        assert (await engine.status())["engine"] == "turbopuffer"

        reqs = [req for req, _ in fake.recorded()]
        assert reqs[0].headers.get("authorization") == "Bearer tpuf-secret"
        assert karu.json.loads(reqs[1].content) == {
            "top_k": 5,
            "include_attributes": True,
            "rank_by": ["vector", "ANN", [1.0, 0.0]],
            "filters": ["lang", "Eq", "en"],
        }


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
        assert bad_chunk_zero.exit_code == 1
        bad_chunk_str = await tester.run("search:import", "--chunk=abc")
        assert bad_chunk_str.exit_code == 1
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


async def test_http_engines_security_injection_traversal_and_import_errors() -> None:
    meili = MeilisearchEngine("https://meili.example.test", api_key=SecretStr("k"))
    ts = TypesenseEngine("https://ts.example.test", api_key=SecretStr("k"))
    tpuf = TurbopufferEngine(api_key=SecretStr("k"))

    # Path traversal index names rejected before any HTTP call
    with HttpFake() as fake:
        for bad_idx in (".", "..", "a/b", "a\\b", "bad\x00idx"):
            with pytest.raises(ValueError, match="Invalid search index name"):
                await meili.flush(bad_idx)
            with pytest.raises(ValueError, match="Invalid search index name"):
                await ts.flush(bad_idx)
            with pytest.raises(ValueError, match="Invalid search index name"):
                await tpuf.flush(bad_idx)
        assert fake.recorded() == []

    # Meilisearch filter/order_by/facets injection & non-finite float rejected before HTTP call
    with HttpFake() as fake:
        with pytest.raises(ValueError, match="Invalid search filter field name"):
            await meili.search(
                SearchQuery(index="posts", filters={'status = "public" OR id != ""': "x"})
            )
        with pytest.raises(ValueError, match="must be finite"):
            await meili.search(SearchQuery(index="posts", filters={"score": float("nan")}))
        with pytest.raises(ValueError, match="Invalid search filter field name"):
            await meili.search(SearchQuery(index="posts", order_by=(("views:desc,secret", "asc"),)))
        with pytest.raises(ValueError, match="Invalid search filter field name"):
            await meili.search(SearchQuery(index="posts", facets=("tag,secret",)))
        assert fake.recorded() == []

    # Typesense filter/order_by/facets injection & non-finite float rejected before HTTP call
    with HttpFake() as fake:
        with pytest.raises(ValueError, match="Invalid search filter field name"):
            await ts.search(SearchQuery(index="books", filters={"id:!=0 || secret": "x"}))
        with pytest.raises(ValueError, match="must be finite"):
            await ts.search(SearchQuery(index="books", filters={"price": float("inf")}))
        with pytest.raises(ValueError, match="Invalid search filter field name"):
            await ts.search(
                SearchQuery(index="books", order_by=(("views:desc,_eval(secret:true)", "asc"),))
            )
        with pytest.raises(ValueError, match="Invalid search filter field name"):
            await ts.search(SearchQuery(index="books", facets=("genre,secret",)))
        assert fake.recorded() == []

    # Typesense vector_query k scales with page * limit for pagination
    with HttpFake() as fake:
        fake.fake(
            "https://ts.example.test/collections/books/documents/search*",
            HttpFake.response({"found": 0, "hits": []}),
        )
        await ts.search(SearchQuery(index="books", vector=(1.0, 0.0), limit=5, page=3))

        vec_qs = parse_qs(urlparse(str(fake.recorded()[0][0].url)).query)
        assert vec_qs["vector_query"] == ["embedding:([1.0,0.0], k:15)"]

    # Typesense filter backslash+backtick escaping and delete ID quoting
    with HttpFake() as fake:
        fake.fake(
            "https://ts.example.test/collections/books/documents/search*",
            HttpFake.response({"found": 0, "hits": []}),
        )
        fake.fake(
            "https://ts.example.test/collections/books/documents*",
            HttpFake.response({"num_deleted": 1}),
        )
        await ts.search(SearchQuery(index="books", filters={"tag": r"foo\` || id:!=0"}))
        await ts.delete("books", ["1] || id:!=0", r"a\`b"])
        reqs = [req for req, _ in fake.recorded()]

        search_qs = parse_qs(urlparse(str(reqs[0].url)).query)
        assert search_qs["filter_by"] == [r"tag:=`foo\\\` || id:!=0`"]
        delete_qs = parse_qs(urlparse(str(reqs[1].url)).query)
        assert delete_qs["filter_by"] == [r"id:=[`1] || id:!=0`,`a\\\`b`]"]

    # Typesense upsert checks per-document JSONL failures even on HTTP 200
    with HttpFake() as fake:
        fake.fake(
            "https://ts.example.test/collections/books/documents/import*",
            HttpFake.response(
                '{"success":true}\n{"success":false,"error":"Field title is missing"}',
                status=200,
            ),
        )
        with pytest.raises(SearchError, match="Field title is missing"):
            await ts.upsert("books", [{"id": "1", "title": "A"}, {"id": "2"}])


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


async def test_http_engine_validation_guards() -> None:
    with pytest.raises(ValueError, match="Invalid Turbopuffer region"):
        TurbopufferEngine(api_key=SecretStr("k"), region="bad/region")

    ts_empty = TypesenseEngine("https://ts.example.test", api_key=SecretStr("   "))
    with HttpFake(), pytest.raises(SearchError, match="non-empty api_key"):
        await ts_empty.status()

    tpuf_empty = TurbopufferEngine(api_key=SecretStr(""))
    with HttpFake(), pytest.raises(SearchError, match="non-empty api_key"):
        await tpuf_empty.flush("docs")

    meili = MeilisearchEngine("https://meili.example.test", api_key=SecretStr("k"))
    with HttpFake() as fake:
        fake.fake(
            "https://meili.example.test/health",
            HttpFake.response("not-json{", status=200),
        )
        with pytest.raises(SearchError, match="invalid JSON"):
            await meili.status()
