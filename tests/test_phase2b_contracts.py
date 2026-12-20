"""Runs Phase 2b model contracts across SQLite memory, WAL, Postgres, and replica routing."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import pytest

from karu import model
from karu._internal.json import SecretStr
from karu.config.models import DatabaseConfig
from karu.db import DB, QueryEvent, open_db
from karu.testing.contracts import (
    contract_model_aggregates_and_writes,
    contract_model_crud_and_refresh,
    contract_model_morphs_and_json,
    contract_model_relationships,
)
from karu.testing.contracts._model_schema import Author, Post, Role, create_contract_schema


def _postgres_url() -> str | None:
    return os.environ.get("KARU_TEST_POSTGRES_URL")


def _with_search_path(pg_url: str, schema_name: str) -> str:
    parsed = urlparse(pg_url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing = params.get("options", "").strip()
    opt = f"-csearch_path={schema_name}"
    params["options"] = f"{existing} {opt}".strip() if existing else opt
    return urlunparse(parsed._replace(query=urlencode(params)))


@asynccontextmanager
async def _isolated_pg_schema(pg_url: str) -> AsyncGenerator[str]:
    schema_name = f"karu_t_{uuid.uuid4().hex[:12]}"
    admin = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    try:
        await admin.exec(f'CREATE SCHEMA "{schema_name}"')
        yield _with_search_path(pg_url, schema_name)
    finally:
        try:
            await admin.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        finally:
            await admin.close()


@pytest.fixture(params=["sqlite_memory", "sqlite_wal", "postgres"])
async def contract_db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[DB]:
    backend = request.param
    if backend == "sqlite_memory":
        db = open_db(DatabaseConfig(url=SecretStr("sqlite+aiosqlite:///:memory:")))
        try:
            yield db
        finally:
            await db.close()
    elif backend == "sqlite_wal":
        db = open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'p2b.db'}")))
        try:
            yield db
        finally:
            await db.close()
    else:
        pg_url = _postgres_url()
        if not pg_url:
            pytest.skip("KARU_TEST_POSTGRES_URL not set")
        async with _isolated_pg_schema(pg_url) as scoped_url:
            db = open_db(DatabaseConfig(url=SecretStr(scoped_url)))
            try:
                yield db
            finally:
                await db.close()


async def test_contract_model_crud_and_refresh(contract_db: DB) -> None:
    await contract_model_crud_and_refresh(contract_db)


async def test_contract_model_relationships(contract_db: DB) -> None:
    await contract_model_relationships(contract_db)


async def test_contract_model_aggregates_and_writes(contract_db: DB) -> None:
    await contract_model_aggregates_and_writes(contract_db)


async def test_contract_model_morphs_and_json(contract_db: DB) -> None:
    await contract_model_morphs_and_json(contract_db)


async def _assert_writer_read_invariant(db: DB) -> None:
    """Verify refresh/fresh, locking eager loads, and M2M writes never read from replicas."""
    await create_contract_schema(db)
    events: list[QueryEvent] = []
    db.on_query(events.append)

    author = await model.create(Author, {"name": "Alice"}, db=db)
    await model.create(Post, {"author_id": author.id, "title": "Hello"}, db=db)
    r1 = await model.create(Role, {"name": "reader"}, db=db)
    r2 = await model.create(Role, {"name": "writer"}, db=db)

    # 1. refresh() and fresh() must hit primary (sticky=False so replica would otherwise be used).
    events.clear()
    await model.refresh(author, db=db)
    await model.fresh(author, db=db)
    assert events and all(not e.is_replica for e in events)

    # 2. lock_for_update().with_(...) must run ALL eager-load queries on primary writer.
    events.clear()
    async with db.transaction():
        locked = await (
            model.query(Author, db=db).lock_for_update().with_("posts").find_or_fail(author.id)
        )
        assert locked.posts is not None and len(locked.posts) == 1
    assert events and all(not e.is_replica for e in events)

    # 3. Scoped M2M writes (attach_missing, sync, toggle) must run ALL internal reads on primary.
    events.clear()
    await model.attach_missing(author, [r1.id], relation="roles", db=db)
    await model.sync(author, [r1.id, r2.id], relation="roles", db=db)
    await model.toggle(author, [r2.id], relation="roles", db=db)
    assert events and all(not e.is_replica for e in events)


async def test_writer_read_invariant_with_replicas_sqlite_wal(tmp_path: Path) -> None:
    url = f"sqlite+aiosqlite:///{tmp_path / 'replica.db'}"
    db = open_db(DatabaseConfig(url=SecretStr(url), read_urls=(SecretStr(url),), sticky=False))
    try:
        await _assert_writer_read_invariant(db)
    finally:
        await db.close()


async def test_writer_read_invariant_with_replicas_postgres() -> None:
    pg_url = _postgres_url()
    if not pg_url:
        pytest.skip("KARU_TEST_POSTGRES_URL not set")
    async with _isolated_pg_schema(pg_url) as scoped_url:
        db = open_db(
            DatabaseConfig(
                url=SecretStr(scoped_url),
                read_urls=(SecretStr(scoped_url),),
                sticky=False,
            )
        )
        try:
            await _assert_writer_read_invariant(db)
        finally:
            await db.close()
