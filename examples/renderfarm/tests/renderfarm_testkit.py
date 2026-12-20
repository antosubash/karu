"""Shared fixtures. ``examples/renderfarm`` is put on ``sys.path`` (tests/ has no __init__)."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from karu.config import read_testing_env  # noqa: E402
from karu.crypt import generate_key  # noqa: E402
from karu.testing import TestClient  # noqa: E402
from renderfarm.bootstrap import create_options  # noqa: E402

TEST_KEY = generate_key()


def testing_env(tmp_path: Path, **overrides: str):
    values = {
        "APP_KEY": TEST_KEY,
        "APP_URL": "http://localhost",
        "QUEUE_DRIVER": "database",
        "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'rf.db'}",
        "RENDERFARM_STORAGE": str(tmp_path / "storage"),
        "RENDERFARM_FRAME_MS": "5",
        "REDIS_URL": "",
        "LOG_CHANNEL": "discard",
    }
    values.update(overrides)
    return read_testing_env(values, root=tmp_path)


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[TestClient]:
    """App on a file-backed SQLite DB (so worker units and the test see the same data)."""
    async with TestClient(create_options(testing_env(tmp_path))) as c:
        await c.app.migrator().run()
        yield c
