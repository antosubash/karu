"""Reuse ``karu.testing.contracts`` against the databases Relay runs on, plus Relay's own models."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from relay_testkit import PG_URL, make_app, postgres_available

from karu import model
from karu.config import DatabaseConfig
from karu.crypt import Encrypted, SecretStr
from karu.db import DB, open_db
from karu.testing import TestClient
from karu.testing.contracts import (
    contract_crud_and_query_builder,
    contract_json_decimal_and_listeners,
    contract_model_crud_and_refresh,
    contract_model_relationships,
    contract_transactions_and_savepoints,
)
from relay.models import Message, Room, User

BACKENDS = ["sqlite", pytest.param("postgres", marks=pytest.mark.integration)]


@pytest.fixture(params=BACKENDS)
async def contract_db(request: pytest.FixtureRequest, tmp_path: object) -> AsyncIterator[DB]:
    if request.param == "postgres":
        if not postgres_available():
            pytest.skip("Postgres not reachable")
        url = PG_URL
    else:
        url = "sqlite+aiosqlite:///:memory:"
    db = open_db(DatabaseConfig(url=SecretStr(url)))
    try:
        yield db
    finally:
        if request.param == "postgres":
            for table in ("contract_items", "contract_orgs", "contract_tx", "contract_types"):
                await db.exec(f"DROP TABLE IF EXISTS {table} CASCADE")
        await db.close()


async def test_contract_crud_and_query_builder(contract_db: DB) -> None:
    await contract_crud_and_query_builder(contract_db)


async def test_contract_transactions_and_savepoints(contract_db: DB) -> None:
    await contract_transactions_and_savepoints(contract_db)


async def test_contract_json_decimal_and_listeners(contract_db: DB) -> None:
    await contract_json_decimal_and_listeners(contract_db)


async def test_contract_models_on_sqlite() -> None:
    db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    try:
        await contract_model_crud_and_refresh(db)
        await contract_model_relationships(db)
    finally:
        await db.close()


async def test_relay_models_relations_and_encryption() -> None:
    async with TestClient(make_app()) as client, client.refresh_database(), client.scope():
        u = await model.create(User, {"name": "a", "email": "a@x.io", "api_token_hash": "h"})
        room = await model.create(Room, {"slug": "r", "name": "R", "owner_id": u.id})
        await model.attach(room, [u.id], relation="members")
        await model.create(Message, {"room_id": room.id, "user_id": u.id, "body": Encrypted("x")})
        loaded = await model.load(room, "members", "messages")
        assert [m.name for m in loaded.members] == ["a"]
        assert loaded.messages[0].body == Encrypted("x")
        rooms = await model.load(u, "rooms")
        assert [r.slug for r in rooms.rooms] == ["r"]
