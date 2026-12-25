"""Shared test setup for the starter: every test builds its own application."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest

from app.bootstrap import STARTER_ROOT, create_options
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.testing import TestClient


@pytest.fixture
async def client() -> AsyncGenerator[TestClient]:
    """A client for the real application, configured for testing."""
    values = {
        "APP_KEY": generate_key(),
        # Not UTC, so that a test notices a time that is not converted to local time.
        "APP_TIMEZONE": "Asia/Kolkata",
        "SESSION_SECURE_COOKIE": "false",
    }
    env = read_testing_env(values, root=STARTER_ROOT)
    async with TestClient(create_options(env)) as test_client:
        yield test_client
