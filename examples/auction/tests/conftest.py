"""Fixtures. ``auction_testkit`` puts ``examples/auction`` on ``sys.path``."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import pytest

from auction_testkit import build_client
from karu.testing import TestClient


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(pytest.mark.timeout(300))


@pytest.fixture
def make_client() -> Callable[..., TestClient]:
    """Factory returning an unstarted ``TestClient`` with env overrides."""
    return build_client


@pytest.fixture
async def client() -> AsyncIterator[TestClient]:
    async with build_client() as c:
        result = await c.command().run("migrate")
        if result.exit_code != 0:
            raise RuntimeError(result.output)
        yield c
