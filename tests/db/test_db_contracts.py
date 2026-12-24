"""Runs the reusable Phase 2a DB contract suite against SQLite memory, WAL file, and Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlparse

import pytest

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, open_db
from karu.testing.contracts import (
    contract_crud_and_query_builder,
    contract_db_session_replicas,
    contract_db_sessions,
    contract_json_decimal_and_listeners,
    contract_orm_models,
    contract_postgres_concurrent_index,
    contract_replicas_and_sticky,
    contract_schema_and_migrations,
    contract_transactions_and_savepoints,
)


@pytest.fixture(params=["sqlite_memory", "sqlite_wal", "postgres"])
def contract_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "postgres":
        return request.getfixturevalue("pg_schema_url")
    if request.param == "sqlite_wal":
        return f"sqlite:///{tmp_path / 'contract.db'}"
    return "sqlite:///:memory:"


@pytest.fixture
async def contract_db(contract_url: str) -> AsyncIterator[DB]:
    db = open_db(DatabaseConfig(url=SecretStr(contract_url)))
    try:
        yield db
    finally:
        await db.close()


async def test_contract_crud_and_query_builder(contract_db: DB) -> None:
    await contract_crud_and_query_builder(contract_db)


async def test_contract_transactions_and_savepoints(contract_db: DB) -> None:
    await contract_transactions_and_savepoints(contract_db)


async def test_contract_db_sessions(contract_db: DB) -> None:
    await contract_db_sessions(contract_db)


async def test_contract_orm_models(contract_db: DB) -> None:
    await contract_orm_models(contract_db)


async def test_contract_schema_and_migrations(contract_db: DB) -> None:
    await contract_schema_and_migrations(contract_db)


async def test_contract_json_decimal_and_listeners(contract_db: DB) -> None:
    await contract_json_decimal_and_listeners(contract_db)


async def test_contract_replicas_and_sticky_sqlite_wal(tmp_path: Path) -> None:
    db_file = tmp_path / "sticky.db"
    url = f"sqlite+aiosqlite:///{db_file}"
    db = open_db(DatabaseConfig(url=SecretStr(url), read_urls=(SecretStr(url),), sticky=True))
    try:
        await contract_replicas_and_sticky(db)
        await contract_db_session_replicas(db)
    finally:
        await db.close()


async def test_contract_postgres_concurrent_index_and_password_provider(
    pg_schema_url: str,
) -> None:
    password = urlparse(pg_schema_url).password or ""
    pw_calls = 0

    async def _provider() -> str:
        nonlocal pw_calls
        pw_calls += 1
        return password

    db = open_db(
        DatabaseConfig(
            url=SecretStr(pg_schema_url),
            read_urls=(SecretStr(pg_schema_url),),
            sticky=True,
        ),
        password_provider=_provider,
    )
    try:
        await contract_postgres_concurrent_index(db)
        await contract_replicas_and_sticky(db)
        await contract_db_session_replicas(db)
        assert pw_calls >= 1
    finally:
        await db.close()
