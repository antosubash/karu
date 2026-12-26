"""Tests for the query builder's full-text, vector and raw ordering, and PgVectorSearchEngine."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from karu import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DialectCapabilityError, InvalidIdentifierError, Vector, open_db, raw
from karu.db.dialect import PostgresDialect
from karu.db.query import Query
from karu.db.registry import TableRegistry
from karu.schema import Schema
from karu.search import PgVectorSearchEngine, SearchError, SearchQuery
from karu.search.engines import create_pgvector_documents_table


@dataclass
class _StubPostgresDB:
    dialect: Any = field(default_factory=PostgresDialect)
    registry: TableRegistry = field(default_factory=TableRegistry)

    def table(self, name: str) -> Query:
        return Query(self, name)


async def test_where_full_text_sqlite_live_single_and_multi_column(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'fts.db'}")))
    try:
        schema = Schema(db)
        await schema.create(
            "articles",
            lambda t: (t.id(), t.string("title"), t.text("body")),
        )
        await db.table("articles").insert_many(
            [
                {"title": "Async Python Guide", "body": "Building fast ASGI servers"},
                {"title": "100% Pure Rust", "body": "Memory_safe systems programming"},
                {"title": "Karu Search", "body": "Unified full text and vector search in Python"},
            ]
        )

        # Single column case-insensitive multi-token match
        rows = await db.table("articles").where_full_text("title", "python async").get()
        assert [r["title"] for r in rows] == ["Async Python Guide"]

        # Multi-column match spanning title + body
        multi = await db.table("articles").where_full_text(("title", "body"), "karu python").get()
        assert [r["title"] for r in multi] == ["Karu Search"]

        # Escapes SQL LIKE wildcards (% and _)
        pct = await db.table("articles").where_full_text("title", "100%").get()
        assert [r["title"] for r in pct] == ["100% Pure Rust"]
        underscore = await db.table("articles").where_full_text("body", "memory_safe").get()
        assert [r["title"] for r in underscore] == ["100% Pure Rust"]

        # Non-matching literal wildcard does not act as SQL wildcard
        no_match = await db.table("articles").where_full_text("body", "memoryXsafe").get()
        assert no_match == []

        # Empty/whitespace query matches no rows
        empty = await db.table("articles").where_full_text("title", "   ").get()
        assert empty == []
    finally:
        await db.close()


async def test_where_full_text_on_sqlite_takes_any_number_of_words(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'fts.db'}")))
    try:
        await Schema(db).create("notes", lambda t: (t.id(), t.text("a").nullable(), t.text("b")))
        words = [f"word{number}/%" for number in range(4_000)]
        await db.table("notes").insert_many(
            [
                {"a": " ".join(words), "b": "É last"},
                {"a": None, "b": " ".join(words[1:])},
                {"a": None, "b": "none"},
            ]
        )
        for query, found in ((" ".join([*words, "É", "LAST"]), [1]), ("none", [3]), ("x", [])):
            both = db.table("notes").where_full_text(("a", "b"), query)
            assert await both.pluck("id") == found, query[:20]
    finally:
        await db.close()


def test_where_full_text_postgres_compilation_and_validation() -> None:
    pg_db = _StubPostgresDB()
    stmt = (
        pg_db.table("articles")
        .where_full_text(("title", "body"), "karu search", language="simple")
        .to_select()
    )
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "to_tsvector('simple'" in sql
    assert "coalesce(articles.title, '')" in sql
    assert "coalesce(articles.body, '')" in sql
    assert "@@ plainto_tsquery('simple'" in sql
    assert "karu search" in compiled.params.values()

    with pytest.raises(ValueError, match="at least one column"):
        pg_db.table("articles").where_full_text((), "hello")
    with pytest.raises(InvalidIdentifierError):
        pg_db.table("articles").where_full_text("title; DROP TABLE articles", "hello")
    with pytest.raises(InvalidIdentifierError):
        pg_db.table("articles").where_full_text("title", "hello", language="english'; DROP--")


@pytest.mark.parametrize(
    ("metric", "expected_op"),
    [
        ("cosine", "<=>"),
        ("l2", "<->"),
        ("inner_product", "<#>"),
    ],
)
def test_order_by_vector_distance_postgres_compilation(metric: Any, expected_op: str) -> None:
    pg_db = _StubPostgresDB()
    stmt = (
        pg_db.table("embeddings")
        .order_by_vector_distance("embedding", [0.1, 0.2, 0.3], metric=metric)
        .limit(5)
        .to_select()
    )
    compiled = stmt.compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert f"embeddings.embedding {expected_op} CAST(" in sql
    assert "AS vector)" in sql
    assert "[0.1,0.2,0.3]" in compiled.params.values()


async def test_order_by_vector_distance_sqlite_capability_and_validation(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'vec.db'}")))
    try:
        q = db.table("embeddings").order_by_vector_distance("embedding", [1.0, 2.0])
        with pytest.raises(DialectCapabilityError, match="Vector distance ordering"):
            q.to_select()

        with pytest.raises(InvalidIdentifierError):
            db.table("embeddings").order_by_vector_distance("bad col", [1.0])
        with pytest.raises(ValueError, match="at least one element"):
            db.table("embeddings").order_by_vector_distance("embedding", [])
        with pytest.raises(ValueError, match="finite"):
            db.table("embeddings").order_by_vector_distance("embedding", [float("nan")])
        with pytest.raises(ValueError, match="finite"):
            db.table("embeddings").order_by_vector_distance("embedding", [float("inf")])
        with pytest.raises(ValueError, match="Unsupported vector distance metric"):
            db.table("embeddings").order_by_vector_distance(
                "embedding",
                [1.0],
                metric="manhattan",  # type: ignore[arg-type]
            )
        with pytest.raises(TypeError, match="sequence of finite floats"):
            db.table("embeddings").order_by_vector_distance(
                "embedding",
                "[1.0, 2.0]",  # type: ignore[arg-type]
            )
    finally:
        await db.close()


async def test_pgvector_search_engine_needs_a_vector_or_an_embedder() -> None:
    engine = PgVectorSearchEngine(_StubPostgresDB())

    with pytest.raises(SearchError, match=r"requires query\.vector or an embedder"):
        await engine.search(SearchQuery(index="articles", query="hello"))

    with pytest.raises(SearchError, match="requires 'embedding'"):
        await engine.upsert("articles", [{"id": "1", "title": "no vector"}])


def test_order_by_vector_distance_accepts_vector_instance() -> None:
    pg_db = _StubPostgresDB()
    stmt = (
        pg_db.table("embeddings")
        .order_by_vector_distance("embedding", Vector((0.1, 0.2, 0.3)), metric="cosine")
        .to_select()
    )
    compiled = stmt.compile(dialect=postgresql.dialect())
    assert "embeddings.embedding <=> CAST(" in str(compiled)
    assert "[0.1,0.2,0.3]" in compiled.params.values()


async def test_order_by_accepts_raw_expressions(tmp_path: Path) -> None:
    db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'raw.db'}")))
    try:
        await Schema(db).create("words", lambda t: (t.id(), t.string("word")))
        await db.table("words").insert_many([{"word": "b"}, {"word": "A"}, {"word": "C"}])
        ordered = db.table("words").order_by(raw("lower(word)"), "desc")
        assert await ordered.pluck("word") == ["C", "b", "A"]
    finally:
        await db.close()


@pytest.mark.integration
async def test_pgvector_search_engine_live_postgres(pg_schema_url: str) -> None:
    from karu.db.errors import DBError

    db = open_db(DatabaseConfig(url=SecretStr(pg_schema_url)))
    try:
        try:
            await db.exec("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        except DBError as exc:
            pytest.skip(f"pgvector extension unavailable on Postgres server: {exc}")

        ext_schema = await db.scalar(
            "SELECT n.nspname "
            "FROM pg_extension e "
            "JOIN pg_namespace n ON n.oid = e.extnamespace "
            "WHERE e.extname = 'vector'"
        )
        assert ext_schema == "public"

        await create_pgvector_documents_table(Schema(db), dimensions=3)
        engine = PgVectorSearchEngine(db, metric="cosine")

        await engine.upsert(
            "articles",
            [
                {"id": "1", "title": "Exact", "tag": "draft", "embedding": [1.0, 0.0, 0.0]},
                {"id": "2", "title": "Close", "tag": "pub", "embedding": [0.9, 0.1, 0.0]},
                {"id": "3", "title": "Orthogonal", "tag": "pub", "embedding": [0.0, 1.0, 0.0]},
                {"id": "4", "title": "Opposite", "tag": "pub", "embedding": [-1.0, 0.0, 0.0]},
            ],
        )

        # Unfiltered vector similarity ordering
        nearest = await engine.search(
            SearchQuery(index="articles", vector=(1.0, 0.0, 0.0), limit=2)
        )
        assert nearest.total == 4
        assert [h.id for h in nearest.hits] == ["1", "2"]

        # Post-filtering skips closest draft document and preserves facets + total
        filtered = await engine.search(
            SearchQuery(
                index="articles",
                vector=(1.0, 0.0, 0.0),
                filters={"tag": "pub"},
                facets=("tag",),
                limit=2,
            )
        )
        assert filtered.total == 3
        assert [h.id for h in filtered.hits] == ["2", "3"]
        assert filtered.facets == {"tag": {"pub": 3}}

        await engine.delete("articles", ["2"])
        after_delete = await engine.search(
            SearchQuery(index="articles", vector=(1.0, 0.0, 0.0), filters={"tag": "pub"}, limit=5)
        )
        assert [h.id for h in after_delete.hits] == ["3", "4"]

        await engine.flush("articles")
        empty = await engine.search(SearchQuery(index="articles", vector=(1.0, 0.0, 0.0), limit=5))
        assert empty.total == 0 and empty.hits == ()
    finally:
        await db.close()
