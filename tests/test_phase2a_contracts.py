"""Runs the reusable Phase 2a DB contract suite against SQLite memory, WAL file, and Postgres."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlparse

import pytest

from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, open_db
from karu.testing.contracts import (
    contract_crud_and_query_builder,
    contract_json_decimal_and_listeners,
    contract_postgres_concurrent_index,
    contract_replicas_and_sticky,
    contract_schema_and_migrations,
    contract_transactions_and_savepoints,
)


def _postgres_url() -> str | None:
    return os.environ.get("KARU_TEST_POSTGRES_URL")


@pytest.fixture(params=["sqlite_memory", "sqlite_wal", "postgres"])
async def contract_db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[DB]:
    backend = request.param
    if backend == "sqlite_memory":
        db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
    elif backend == "sqlite_wal":
        db_file = tmp_path / "contract.db"
        db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{db_file}")))
    else:
        pg_url = _postgres_url()
        if not pg_url:
            pytest.skip("KARU_TEST_POSTGRES_URL not set")
        db = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    try:
        yield db
    finally:
        await db.close()


async def test_contract_crud_and_query_builder(contract_db: DB) -> None:
    await contract_crud_and_query_builder(contract_db)


async def test_contract_transactions_and_savepoints(contract_db: DB) -> None:
    await contract_transactions_and_savepoints(contract_db)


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
    finally:
        await db.close()


async def test_contract_postgres_concurrent_index_and_password_provider() -> None:
    pg_url = _postgres_url()
    if not pg_url:
        pytest.skip("KARU_TEST_POSTGRES_URL not set")

    parsed = urlparse(pg_url)
    password = parsed.password or ""
    pw_calls = 0

    async def _provider() -> str:
        nonlocal pw_calls
        pw_calls += 1
        return password

    db = open_db(
        DatabaseConfig(url=SecretStr(pg_url), read_urls=(SecretStr(pg_url),), sticky=True),
        password_provider=_provider,
    )
    try:
        await contract_postgres_concurrent_index(db)
        await contract_replicas_and_sticky(db)
        assert pw_calls >= 1
    finally:
        await db.close()
