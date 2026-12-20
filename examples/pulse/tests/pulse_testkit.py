"""Shared fixtures for Pulse tests (in-process SQLite tier + integration helpers)."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

PULSE_ROOT = Path(__file__).resolve().parent.parent
if str(PULSE_ROOT) not in sys.path:
    sys.path.insert(0, str(PULSE_ROOT))

from karu import App  # noqa: E402
from karu.config import read_testing_env  # noqa: E402
from karu.crypt import generate_key  # noqa: E402
from karu.testing import TestClient  # noqa: E402
from pulse.bootstrap import create_options  # noqa: E402
from pulse.keys import issue_key  # noqa: E402

ADMIN = "test-admin-token"


def make_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        "APP_KEY": generate_key(),
        "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'pulse.db'}",
        "PULSE_ADMIN_TOKEN": ADMIN,
        "PULSE_ROLLUP_INTERVAL": "3600",  # ticks are driven manually in tests
        "PULSE_SAMPLE_ODDS": "0/1",
        "PULSE_PRUNE_ODDS": "0/1",
    }
    env.update(extra)
    return env


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[TestClient]:
    app = App(create_options(read_testing_env(make_env(tmp_path))))
    async with TestClient(app) as c:
        await app.migrator().run()
        yield c
    await app.close()


@pytest.fixture
async def api_key(client: TestClient) -> str:
    async with client.app.scope():
        _, plain = await issue_key("tests", 1000)
    return plain


def auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}
