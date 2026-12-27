"""Shared test setup for the starter: every test builds its own application."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncGenerator

import pytest

from app.bootstrap import STARTER_ROOT, create_options
from karu.config import Config, Env, read_testing_env
from karu.crypt import generate_key
from karu.testing import TestClient


@pytest.fixture
async def client() -> AsyncGenerator[TestClient]:
    """A client for the real application, configured for testing."""
    values = {
        "APP_KEY": generate_key(),
        "SESSION_SECURE_COOKIE": "false",
    }
    env = read_testing_env(values, root=STARTER_ROOT)
    opts = create_options(env)
    prev = opts.configure

    def _configure(cfg: Config, env_: Env) -> Config:
        updated = prev(cfg, env_) if prev is not None else None
        base = updated if updated is not None else cfg
        # Not UTC, so that a test notices a time that is not converted to local time.
        return dataclasses.replace(base, app=dataclasses.replace(base.app, timezone="Asia/Kolkata"))

    async with TestClient(dataclasses.replace(opts, configure=_configure)) as test_client:
        yield test_client
