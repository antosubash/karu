"""The databases and the app that the tests run with."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from admin_app import Browser, app_options
from karu.testing import postgres_schema


@pytest.fixture(params=["sqlite", "postgresql"])
async def database(request: pytest.FixtureRequest) -> AsyncGenerator[str]:
    """The URL of an empty database, once for each kind that Karu supports."""
    if request.param == "sqlite":
        yield "sqlite+aiosqlite:///:memory:"
        return
    async with postgres_schema() as url:
        yield url


@pytest.fixture
async def client(database: str) -> AsyncGenerator[Browser]:
    """The app with the panel, on each kind of database."""
    options = app_options(DB_URL=database)
    async with Browser(options) as test_client, test_client.refresh_database():
        yield test_client
