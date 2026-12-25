"""Shared pytest hooks for the framework suite."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Callable, Generator
from pathlib import Path
from typing import Any

import pytest

from karu.testing.services import (
    POSTGRES_URL_ENV,
    REDIS_URL_ENV,
    is_connection_refused,
    postgres_schema,
)


@pytest.fixture
def new_pg_schema() -> Callable[[], contextlib.AbstractAsyncContextManager[str]]:
    """For a test or fixture that only sometimes needs a schema."""
    return postgres_schema


@pytest.fixture
async def pg_schema_url() -> AsyncGenerator[str]:
    """Create an isolated PostgreSQL schema for a test and drop it on teardown."""
    async with postgres_schema() as url:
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
