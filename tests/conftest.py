"""Shared pytest hooks for the framework suite."""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncGenerator, Callable, Generator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

import pytest

from karu.testing.services import (
    POSTGRES_URL_ENV,
    REDIS_URL_ENV,
    is_connection_refused,
    require_postgres,
)


def with_pg_search_path(pg_url: str, schema_name: str) -> str:
    """Append ``-csearch_path=<schema_name>,public`` to a Postgres URL's ``options`` param."""
    parsed = urlparse(pg_url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing = params.get("options", "").strip()
    opt = f"-csearch_path={schema_name},public"
    params["options"] = f"{existing} {opt}".strip() if existing else opt
    return urlunparse(parsed._replace(query=urlencode(params, quote_via=quote)))


@contextlib.asynccontextmanager
async def pg_schema() -> AsyncGenerator[str]:
    """Create an isolated PostgreSQL schema, yield its URL and drop it afterwards."""
    from karu._internal.json import SecretStr
    from karu.config.models import DatabaseConfig
    from karu.db import open_db

    pg_url = require_postgres()
    schema_name = f"karu_t_{uuid.uuid4().hex[:12]}"
    admin = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    schema_created = False
    try:
        await admin.exec(f'CREATE SCHEMA "{schema_name}"')
        schema_created = True
        yield with_pg_search_path(pg_url, schema_name)
    finally:
        try:
            if schema_created:
                await admin.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        finally:
            await admin.close()


@pytest.fixture
def new_pg_schema() -> Callable[[], contextlib.AbstractAsyncContextManager[str]]:
    """For a test or fixture that only sometimes needs a schema."""
    return pg_schema


@pytest.fixture
async def pg_schema_url() -> AsyncGenerator[str]:
    """Create an isolated PostgreSQL schema for a test and drop it on teardown."""
    async with pg_schema() as url:
        yield url


@pytest.fixture(params=["sqlite", "postgresql"])
def db_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    """Return the URL of an empty database, once per supported dialect."""
    if request.param == "postgresql":
        return request.getfixturevalue("pg_schema_url")
    return f"sqlite:///{tmp_path / 'test.db'}"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[Any]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Turn 'connection refused' to a live Redis/Postgres into a skip naming the env var.

    A fresh clone without services (or with them on other ports) should look healthy, not broken.
    """
    report = yield
    if report.failed and call.excinfo is not None and is_connection_refused(call.excinfo.value):
        report.outcome = "skipped"
        report.longrepr = (
            str(item.path),
            item.location[1] or 0,
            "Skipped: live service unreachable (connection refused); start Redis/Postgres or set "
            f"{REDIS_URL_ENV} / {POSTGRES_URL_ENV} to reachable instances.",
        )
    return report
