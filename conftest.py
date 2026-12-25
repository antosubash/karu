"""Gives each parallel test process services of its own."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg import sql

from karu.testing.services import POSTGRES_URL_ENV, REDIS_URL_ENV, service_reachable


def pytest_configure(config: pytest.Config) -> None:
    """Point a pytest-xdist worker at its own PostgreSQL database and Redis database.

    Without this, two workers drop each other's tables and keys, and can create the same
    PostgreSQL extension at once, which fails even with IF NOT EXISTS.
    """
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if worker is None:
        return
    if (url := os.environ.get(POSTGRES_URL_ENV)) and service_reachable(url):
        parts = urlsplit(url)
        name = f"{parts.path.lstrip('/')}_{worker}"
        with psycopg.connect(url, autocommit=True) as server:
            database = sql.Identifier(name)
            server.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(database))
            server.execute(sql.SQL("CREATE DATABASE {}").format(database))
        os.environ[POSTGRES_URL_ENV] = parts._replace(path=f"/{name}").geturl()
    if url := os.environ.get(REDIS_URL_ENV):
        # Redis has 16 databases. Publish and subscribe channels stay shared by all of them.
        index = int(worker.removeprefix("gw")) % 16
        os.environ[REDIS_URL_ENV] = urlsplit(url)._replace(path=f"/{index}").geturl()
