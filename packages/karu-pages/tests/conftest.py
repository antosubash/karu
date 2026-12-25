"""The databases and fixtures shared across karu-pages tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
from karu.testing import postgres_schema


@pytest.fixture(params=["sqlite", "postgresql"])
async def database(request: pytest.FixtureRequest) -> AsyncGenerator[str]:
    """Yield an empty database URL for each backend Karu supports (SQLite and PostgreSQL)."""
    if request.param == "sqlite":
        yield "sqlite+aiosqlite:///:memory:"
        return
    async with postgres_schema() as url:
        yield url
