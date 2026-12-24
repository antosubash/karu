"""Hidden and encrypted model columns must never reach a search index on any write path."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import pytest

from karu import App, Options, model
from karu.config.env import read_testing_env
from karu.migrate import Migration
from karu.search import MemorySearchEngine, SearchQuery
from karu.testing import CommandTester, fake_search

_HASH = "$argon2id$v=19$secret-hash"


@model.dataclass(table="users")
class _Member:
    """Index name differs from the table; the document is an explicit field list."""

    id: Annotated[int | None, model.pk()] = None
    email: str
    password: Annotated[str, model.hidden()]
    api_token: Annotated[str | None, model.hidden(name="token_hash")] = None
    pin: Annotated[str | None, model.encrypted()] = None
    deleted_at: Annotated[datetime | None, model.soft_delete_col()] = None

    @classmethod
    def searchable_as(cls) -> str:
        return "members"

    def search_key(self) -> str:
        return str(self.id)

    def to_searchable_array(self) -> dict[str, Any]:
        return {"id": self.id, "email": self.email, "has_pin": self.pin == "1234"}


@model.dataclass(table="users")
class _DumpedUser:
    """Index name equals the table; the document dumps every field and column alias."""

    id: Annotated[int | None, model.pk()] = None
    email: str
    password: Annotated[str, model.hidden()]
    api_token: Annotated[str | None, model.hidden(name="token_hash")] = None
    pin: Annotated[str | None, model.encrypted()] = None

    @classmethod
    def searchable_as(cls) -> str:
        return "users"

    def search_key(self) -> str:
        return str(self.id)

    def to_searchable_array(self) -> dict[str, Any]:
        return {**dataclasses.asdict(self), "token_hash": self.api_token}


@model.dataclass(table="users")
class _NotSearchable:
    __search_index__ = "users"

    id: Annotated[int | None, model.pk()] = None
    email: str
    password: Annotated[str, model.hidden()]


async def _create_users(schema: Any) -> None:
    def _bp(bp: Any) -> None:
        bp.id()
        bp.string("email")
        bp.string("password")
        bp.string("token_hash").nullable()
        bp.text("pin").nullable()
        bp.timestamp_tz("deleted_at").nullable()

    await schema.create("users", _bp)


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[App]:
    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'users.db'}"}),
            search_engine=MemorySearchEngine(),
            searchable_models=(_Member, _DumpedUser),
            migrations=(Migration(name="0001_create_users", up=_create_users),),
        )
    )
    try:
        assert (await CommandTester(app).run("migrate")).exit_code == 0
        yield app
    finally:
        await app.close()


async def _documents(app: App, index: str) -> list[dict[str, Any]]:
    result = await app.search.engine.search(SearchQuery(index=index))
    return [hit.document for hit in result.hits]


async def _seed_without_sync(app: App) -> None:
    async with app.scope():
        with app.search.without_syncing_to_search():
            for email in ("ada@example.test", "gone@example.test"):
                member = await model.create(
                    _Member,
                    {"email": email, "password": _HASH, "api_token": "tok", "pin": "1234"},
                )
                if email.startswith("gone"):
                    await model.delete(member)


async def test_import_indexes_the_models_own_document(app: App) -> None:
    await _seed_without_sync(app)

    result = await CommandTester(app).run("search:import", "members")

    assert result.exit_code == 0, result.output
    # Encrypted columns are decrypted for the model, and soft-deleted rows are skipped.
    assert await _documents(app, "members") == [
        {"id": "1", "email": "ada@example.test", "has_pin": True}
    ]


async def test_import_drops_hidden_columns_from_dumped_documents(app: App) -> None:
    await _seed_without_sync(app)

    result = await CommandTester(app).run("search:import", "users")

    assert result.exit_code == 0, result.output
    documents = await _documents(app, "users")
    assert [set(doc) for doc in documents] == [{"id", "email"}] * 2


async def test_lifecycle_sync_and_manual_index_drop_hidden_columns(app: App) -> None:
    async with app.scope():
        user = await model.create(
            _DumpedUser,
            {"email": "ada@example.test", "password": _HASH, "api_token": "tok", "pin": "1"},
        )
        expected = {"id": "1", "email": "ada@example.test"}
        assert await _documents(app, "users") == [expected]

        with fake_search(app) as fake:
            await app.search.index(user)
            assert fake.indexed == [("users", expected)]


async def test_import_refuses_models_without_a_searchable_document(tmp_path: Path) -> None:
    engine = MemorySearchEngine()
    app = App(
        Options(
            env=read_testing_env({"DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'users.db'}"}),
            search_engine=engine,
            searchable_models=(_Member, _NotSearchable),
            migrations=(Migration(name="0001_create_users", up=_create_users),),
        )
    )
    try:
        assert (await CommandTester(app).run("migrate")).exit_code == 0
        await _seed_without_sync(app)

        result = await CommandTester(app).run("search:import")

        assert result.exit_code == 1
        assert "_NotSearchable" in result.output
        assert "to_searchable_array" in result.output
        assert (await engine.status())["indexes"] == {}
    finally:
        await app.close()


async def test_import_checks_what_a_loader_returns(app: App, monkeypatch: Any) -> None:
    async def _rows() -> list[Any]:
        return await app.db.table("users").get()

    async def _objects() -> list[Any]:
        return [object()]

    await _seed_without_sync(app)
    monkeypatch.setattr(_DumpedUser, "all_searchable", _rows, raising=False)
    result = await CommandTester(app).run("search:import", "users")
    assert result.exit_code == 0, result.output
    documents = await _documents(app, "users")
    assert [set(doc) for doc in documents] == [{"id", "email", "deleted_at"}] * 2

    monkeypatch.setattr(_DumpedUser, "all_searchable", _objects)
    result = await CommandTester(app).run("search:import", "users")
    assert result.exit_code == 1
    assert "must return Searchable objects" in " ".join(result.output.split())
