"""Tests for DatabaseSearchEngine instantiated without db_or_app in Options."""

from __future__ import annotations

from karu import Options
from karu.config import read_testing_env
from karu.search import DatabaseSearchEngine, SearchQuery, search_documents_migration
from karu.testing import TestClient


async def test_database_search_engine_in_options_resolves_db_lazily() -> None:
    engine = DatabaseSearchEngine(language="german")
    opts = Options(
        env=read_testing_env(),
        search_engine=engine,
        migrations=(search_documents_migration(language="german"),),
    )
    async with TestClient(opts) as client, client.refresh_database(), client.scope():
        await client.app.search.engine.upsert(
            "posts",
            [{"id": "1", "title": "Willkommen", "body": "Hallo Welt"}],
        )
        result = await client.app.search.engine.search(SearchQuery(index="posts", query="Hallo"))
        assert result.total == 1
        assert result.hits[0].id == "1"
        status = await client.app.search.engine.status()
        assert status["healthy"] is True
        assert status["engine"] == "database"
