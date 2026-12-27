"""The fake must answer like the SQL engines, so the same cases run on every engine."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import UUID

import pytest
from pydantic import MISSING

from karu import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, DBError, Vector, open_db
from karu.schema import Schema
from karu.search import (
    DatabaseSearchEngine,
    MemorySearchEngine,
    PgVectorSearchEngine,
    SearchEngine,
    SearchError,
    SearchQuery,
    create_pgvector_documents_table,
    create_search_documents_table,
    to_json_document,
)
from karu.search.types import extract_document, flatten_searchable_text

_OWNER = UUID("0190a5a0-0000-7000-8000-000000000001")
_NOON_UTC = datetime(2026, 1, 1, 12, tzinfo=UTC)


@dataclass
class _Money:
    currency: str
    amount: Decimal


class _Post:
    __search_filter_only__ = ("status",)

    def __init__(self, key: str, status: str) -> None:
        self.key, self.status = key, status

    @classmethod
    def searchable_as(cls) -> str:
        return "items"

    def search_key(self) -> str:
        return self.key

    def to_searchable_array(self) -> dict[str, Any]:
        title = "Published works" if self.key == "1" else "Notes"
        return {"title": title, "status": self.status}


def _open(url: str) -> DB:
    return open_db(DatabaseConfig(url=SecretStr(url)))


@contextlib.asynccontextmanager
async def _database_engine(url: str) -> AsyncGenerator[SearchEngine]:
    db = _open(url)
    try:
        await create_search_documents_table(Schema(db))
        yield DatabaseSearchEngine(db)
    finally:
        await db.close()


async def _ids(engine: SearchEngine, **query: Any) -> list[str]:
    return [hit.id for hit in (await engine.search(SearchQuery("items", **query))).hits]


class _EngineCases:
    @pytest.mark.parametrize(
        ("filters", "expected"),
        [
            ({"price": Decimal("9.99")}, ["1"]),
            ({"price": 9.99}, ["1"]),
            ({"price": 100}, ["2"]),
            ({"owner": _OWNER}, ["1"]),
            ({"at": _NOON_UTC}, ["1"]),
            ({"at": _NOON_UTC.astimezone(timezone(timedelta(hours=2)))}, ["1"]),
            ({"active": True}, ["1"]),
            ({"active": 1}, ["2"]),
            ({"active": False}, ["3"]),
            ({"tags": "new"}, ["1", "2"]),
            ({"tags": ["new"]}, ["2"]),
            ({"tags": "ne"}, []),
            ({"tags": None}, ["3"]),
            ({"size": {"w": 1}}, ["1"]),
            ({"size": 1}, []),
            ({"size": None}, ["2", "3"]),
            ({'we"ird.key': "yes"}, ["3"]),
            ({"$x": "path"}, ["3"]),
            ({"serial": Decimal("1234567890123456789")}, ["1"]),
            ({"price": 1e20}, []),
            ({"price": 10**400}, []),
            ({"tags": "new\0"}, []),
            ({"size": {"w": "\0"}}, []),
            ({"path": "C:\\u0000"}, ["3"]),
            ({"box": {"a": [1], "b": 2}}, ["3"]),
            ({"id": 2}, ["2"]),
            ({"ratio": None}, ["1", "2", "3"]),
            ({"cost": {"amount": Decimal("9.99"), "currency": "EUR"}}, ["2"]),
            ({"tags": "new", "price": 100}, ["2"]),
        ],
    )
    async def test_filters(
        self, engine: SearchEngine, filters: dict[str, Any], expected: list[str]
    ) -> None:
        await engine.upsert(
            "items",
            [
                {
                    "id": "1",
                    "price": Decimal("9.99"),
                    "owner": _OWNER,
                    "at": _NOON_UTC,
                    "active": True,
                    "tags": ["new", "sale"],
                    "size": {"w": 1},
                    "serial": Decimal("1234567890123456789"),
                },
                {
                    "id": "2",
                    "price": Decimal("100.00"),
                    "serial": 1234567890123456788,
                    "active": 1,
                    "tags": ["new"],
                    "size": None,
                    "cost": _Money("EUR", Decimal("9.99")),
                },
                {
                    "id": "3",
                    "price": "9.99",
                    "path": "C:\\u0000",
                    "active": False,
                    'we"ird.key': "yes",
                    "$x": "path",
                    "box": {"b": 2.0, "a": [1.0]},
                    "ratio": float("nan"),
                },
            ],
        )
        result = await engine.search(SearchQuery("items", filters=filters))
        assert [hit.id for hit in result.hits] == expected
        assert result.total == len(expected)

    async def test_sorting_puts_numbers_before_text_and_missing_values_last(
        self,
        engine: SearchEngine,
    ) -> None:
        ranks = [Decimal("100.00"), Decimal("9.99"), "beta", "Alpha", None, True]
        documents = [{"id": str(n), "rank": rank} for n, rank in enumerate(ranks)]
        await engine.upsert("items", [*documents, {"id": "6"}])

        assert await _ids(engine, order_by=(("rank", "asc"),)) == [
            "5",
            "1",
            "0",
            "3",
            "2",
            "4",
            "6",
        ]
        assert await _ids(engine, order_by=(("rank", "desc"),)) == [
            "2",
            "3",
            "0",
            "1",
            "5",
            "4",
            "6",
        ]
        assert await _ids(engine, order_by=(("rank", "asc"),), limit=2, page=2) == ["0", "3"]

    async def test_sorting_by_several_fields(self, engine: SearchEngine) -> None:
        await engine.upsert("items", [{"id": str(n), "team": n % 2, "score": n} for n in range(4)])
        assert await _ids(engine, order_by=(("team", "desc"), ("score", "asc"))) == [
            "1",
            "3",
            "0",
            "2",
        ]

    async def test_facets_count_list_items_within_the_filter(self, engine: SearchEngine) -> None:
        await engine.upsert(
            "items",
            [
                {"id": "1", "kind": "a", "tags": ["x", "y"], "active": True},
                {"id": "2", "kind": "a", "tags": ["x"], "active": True},
                {"id": "3", "kind": "a", "active": False},
                {"id": "4", "kind": "b", "tags": ["x"]},
            ],
        )
        result = await engine.search(
            SearchQuery("items", filters={"kind": "a"}, facets=("tags", "active", "none"), limit=1)
        )
        assert result.total == 3 and len(result.hits) == 1
        assert result.facets == {
            "tags": {"x": 2, "y": 1},
            "active": {"True": 2, "False": 1},
            "none": {},
        }

    async def test_text_search_returns_the_best_match_first(self, engine: SearchEngine) -> None:
        await engine.upsert(
            "items",
            [
                {"id": "1", "title": "Snakes", "body": "One mention of python here"},
                {"id": "900", "title": "Python", "body": "Python, python and more python"},
            ],
        )
        result = await engine.search(SearchQuery("items", "Python", limit=1))
        assert result.total == 2
        assert [hit.id for hit in result.hits] == ["900"]
        assert result.hits[0].score is not None and result.hits[0].score > 0
        assert await _ids(engine, query="Python", order_by=(("title", "desc"),)) == ["1", "900"]
        assert (await engine.search(SearchQuery("items"))).hits[0].score is None

    async def test_ranking_and_text_of_unusual_values(self, engine: SearchEngine) -> None:
        await engine.upsert(
            "items",
            [
                {"id": "1", "title": "Über", "at": _NOON_UTC, "owner": _OWNER},
                {"id": "2", "title": "Über Über Über", "price": Decimal("10.50")},
            ],
        )
        assert await _ids(engine, query="Über") == ["2", "1"]
        assert await _ids(engine, query="10.50") == ["2"]
        assert await _ids(engine, query="2026") == []

    async def test_case_of_letters_beyond_a_to_z(self, engine: SearchEngine) -> None:
        await engine.upsert(
            "items", [{"id": str(n), "title": t} for n, t in enumerate(["Éc", "éb", "Éa"])]
        )
        assert await _ids(engine, order_by=(("title", "asc"),)) == ["2", "1", "0"]
        assert await _ids(engine, query="ÉB") == ["1"]

    async def test_filter_only_fields_are_not_matched_by_text(self, engine: SearchEngine) -> None:
        await engine.upsert("items", [extract_document(_Post("1", "published"))])
        await engine.upsert("items", [extract_document(_Post("2", "draft"))])
        assert await _ids(engine, query="published") == ["1"]  # from the title of the first
        assert await _ids(engine, query="draft") == []
        assert await _ids(engine, filters={"status": "draft"}) == ["2"]

    async def test_very_long_search_texts(self, engine: SearchEngine) -> None:
        words = " ".join(f"w{n:x}" for n in range(3_000))
        await engine.upsert("items", [{"id": "1", "body": words}, {"id": "2", "body": "w1 w2"}])
        assert await _ids(engine, query=f"{words}\0") == ["1"]

    async def test_large_batches_and_long_documents(self, engine: SearchEngine) -> None:
        words = " ".join(f"w{n:x}" for n in range(200_000))
        documents = [{"id": str(n), "n": n} for n in range(7_000)]
        await engine.upsert("items", [*documents, {"id": "long", "title": "needle", "body": words}])
        assert (await engine.search(SearchQuery("items"))).total == 7_001
        assert await _ids(engine, query="needle") == ["long"]


class TestMemoryEngine(_EngineCases):
    @pytest.fixture
    def engine(self) -> SearchEngine:
        return MemorySearchEngine()


class TestDatabaseEngineOnSqlite(_EngineCases):
    @pytest.fixture
    async def engine(self, tmp_path: Path) -> AsyncIterator[SearchEngine]:
        async with _database_engine(f"sqlite+aiosqlite:///{tmp_path / 'search.db'}") as engine:
            yield engine


@pytest.mark.integration
class TestDatabaseEngineOnPostgres(_EngineCases):
    @pytest.fixture
    async def engine(self, pg_schema_url: str) -> AsyncIterator[SearchEngine]:
        async with _database_engine(pg_schema_url) as engine:
            yield engine


@pytest.mark.parametrize(
    "value", [MISSING, float("nan"), Decimal("Infinity"), Decimal("1e999999999")]
)
def test_a_filter_without_a_json_value_is_refused(value: Any) -> None:
    with pytest.raises(ValueError, match="owner"):
        SearchQuery("items", filters={"owner": value})


async def test_memory_engine_skips_unusable_embeddings() -> None:
    engine = MemorySearchEngine()
    embeddings = {"1": [float("nan"), 1.0], "2": [1.0, 0.0], "3": [1.0]}
    await engine.upsert("items", [{"id": k, "embedding": v} for k, v in embeddings.items()])
    assert await _ids(engine, vector=(1.0, 0.0)) == ["2"]


class _Array:
    """Compares and converts like a NumPy array."""

    def __init__(self, *numbers: float) -> None:
        self.numbers = numbers

    def __eq__(self, other: object) -> Any:
        raise ValueError("The truth value of an array is ambiguous.")

    __hash__ = None

    def tolist(self) -> list[float]:
        return list(self.numbers)


async def test_a_greek_word_is_found_in_any_case_and_inside_a_longer_one(tmp_path: Path) -> None:
    async with _database_engine(f"sqlite+aiosqlite:///{tmp_path / 'search.db'}") as engine:
        for searched in (engine, MemorySearchEngine()):
            await searched.upsert(
                "items",
                [
                    {"id": str(n), "title": title}
                    for n, title in enumerate(["ΟΔΟΣΤΡΩΜΑ", "ΟΔΟΣ", "οδος"])
                ],
            )
            for query in ("ΟΔΟΣ", "οδος"):
                assert sorted(await _ids(searched, query=query)) == ["0", "1", "2"]


async def test_memory_engine_reads_arrays_as_lists() -> None:
    engine = MemorySearchEngine()
    await engine.upsert("items", [{"id": "1", "embedding": _Array(1.0, 0.0)}])
    assert await _ids(engine, vector=(1.0, 0.0)) == ["1"]


async def test_database_engine_refuses_a_vector(tmp_path: Path) -> None:
    async with _database_engine(f"sqlite+aiosqlite:///{tmp_path / 'search.db'}") as engine:
        with pytest.raises(SearchError, match="PgVectorSearchEngine"):
            await _ids(engine, vector=(1.0, 0.0))


def test_a_filter_only_field_that_is_not_in_the_document_is_refused() -> None:
    class Misspelled(_Post):
        __search_filter_only__ = ("stauts",)

    with pytest.raises(ValueError, match="stauts"):
        extract_document(Misspelled("1", "draft"))


def test_documents_keep_secret_and_hidden_mappings_out() -> None:
    class Hidden(dict[str, Any]):
        __karu_hidden__ = True

    class Secret(dict[str, Any]):
        __karu_refuse_json__ = True

    document = {"a": Hidden(x=1), "b": MappingProxyType({"n": Decimal("1.0")})}
    assert to_json_document(document) == {"b": {"n": 1}}
    with pytest.raises(TypeError, match="secret"):
        to_json_document({"nested": [Secret(x=1)]})
    assert to_json_document({"a": {Decimal("1.50")}}) == {"a": [1.5]}
    text = flatten_searchable_text({"id": "1", "a": Hidden(x="hidden")}, vector_field="embedding")
    assert text == "1"


async def test_status_reports_a_missing_table(tmp_path: Path) -> None:
    db = _open(f"sqlite+aiosqlite:///{tmp_path / 'empty.db'}")
    try:
        status = await DatabaseSearchEngine(db).status()
        assert status["healthy"] is False
        assert "search_documents" in status["error"]
    finally:
        await db.close()


@pytest.mark.integration
async def test_a_failed_table_setup_can_be_repeated(pg_schema_url: str) -> None:
    db = _open(pg_schema_url)
    try:
        with pytest.raises(DBError):
            await create_search_documents_table(Schema(db), language="englsh")
        await create_search_documents_table(Schema(db))
        engine = DatabaseSearchEngine(db)
        await engine.upsert("items", [{"id": "1", "title": "python"}])
        assert await _ids(engine, query="python") == ["1"]
    finally:
        await db.close()


@pytest.mark.integration
async def test_postgres_text_search_can_use_its_index(pg_schema_url: str) -> None:
    db = _open(pg_schema_url)
    plans: list[str] = []
    try:
        await create_search_documents_table(Schema(db))
        condition = DatabaseSearchEngine(db)._matching_text(db.table("search_documents"), "python")
        async with db.transaction() as tx:
            await tx.conn.exec_driver_sql("SET LOCAL enable_seqscan = off")
            statement = condition.to_select().compile(
                dialect=tx.conn.dialect, compile_kwargs={"literal_binds": True}
            )
            rows = await tx.conn.exec_driver_sql(f"EXPLAIN {statement}")
            plans = [row[0] for row in rows]
    finally:
        await db.close()
    assert any("search_documents_body_words_index" in line for line in plans), plans


class _SchemaCalls:
    """A PostgreSQL schema that records the order of the calls it gets."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.db = self
        self.dialect = type("Dialect", (), {"name": "postgresql"})

    async def has_table(self, table: str) -> bool:
        return False

    async def ensure_vector_extension(self) -> None:
        self.calls.append("extension")

    async def create(self, table: str, blueprint: Any) -> None:
        self.calls.append(f"create {table}")

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None]:
        self.calls.append("begin")
        yield

    async def exec(self, sql: str) -> None:
        self.calls.append("sql")


@pytest.mark.integration
async def test_pgvector_lists_every_document_without_a_text_or_vector(pg_schema_url: str) -> None:
    async with _database_engine(pg_schema_url) as documents:
        await documents.upsert("items", [{"id": "1", "title": "a"}, {"id": "2", "title": "b"}])
        db = _open(pg_schema_url)
        try:  # without a vector it reads only what both tables have
            engine = PgVectorSearchEngine(db, table="search_documents")
            for query in ("", "  "):
                assert await _ids(engine, query=query) == ["1", "2"]
            with pytest.raises(SearchError, match="embedder"):
                await _ids(engine, query="text")
        finally:
            await db.close()


async def test_pgvector_table_enables_the_extension_first() -> None:
    schema = _SchemaCalls()
    await create_pgvector_documents_table(schema)
    assert schema.calls == ["begin", "extension", "create search_vectors", "sql", "sql"]


@pytest.mark.integration
async def test_pgvector_pages_of_equal_distances_do_not_overlap(pg_schema_url: str) -> None:
    db = _open(pg_schema_url)
    embedded: list[str] = []

    async def _embed(text: str) -> list[float]:
        embedded.append(text)
        return [1.0, 0.0]

    try:
        await db.exec("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        await create_pgvector_documents_table(Schema(db), dimensions=2)
        engine = PgVectorSearchEngine(db, embedder=_embed)
        await engine.upsert("items", [{"id": str(n), "title": "same"} for n in range(30)])
        pages = [await _ids(engine, query="any words", limit=20, page=n) for n in (1, 2)]
        assert sorted(pages[0] + pages[1]) == sorted(str(n) for n in range(30))
        assert embedded[-1] == "any words"
        await engine.upsert("items", [{"id": "v", "embedding": Vector((1.0, 0.0))}])
        hit = (await engine.search(SearchQuery("items", vector=(1.0, 0.0), limit=1))).hits[0]
        assert hit.score == pytest.approx(1.0)
        assert "embedding" not in hit.document
    finally:
        await db.close()


async def test_sqlite_search_handles_many_words_and_pagination_totals(tmp_path: Path) -> None:
    db = _open(f"sqlite+aiosqlite:///{tmp_path / 'search_perf.db'}")
    try:
        await create_search_documents_table(Schema(db))
        engine = DatabaseSearchEngine(db)
        many_words = " ".join(f"word{i}" for i in range(20))
        await engine.upsert(
            "items",
            [
                {"id": "1", "title": f"Alpha {many_words}", "status": "published"},
                {"id": "2", "title": f"Beta {many_words}", "status": "published"},
                {"id": "3", "title": f"Gamma {many_words}", "status": "draft"},
            ],
        )
        # >16 words falls back to json_each cleanly while keeping exact totals across pages
        page1 = await engine.search(
            SearchQuery("items", query=many_words, filters={"status": "published"}, limit=1, page=1)
        )
        assert [h.id for h in page1.hits] == ["1"]
        assert page1.total == 2

        # Out-of-range page returns empty hits with exact total
        page5 = await engine.search(
            SearchQuery("items", query=many_words, filters={"status": "published"}, limit=1, page=5)
        )
        assert page5.hits == ()
        assert page5.total == 2
    finally:
        await db.close()
