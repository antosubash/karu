"""Gives each parallel test process a PostgreSQL database of its own."""

from __future__ import annotations

import os
from typing import LiteralString
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg import sql

from karu.testing.services import POSTGRES_URL_ENV, service_reachable

# The server and the name of the database that this worker made.
_MADE = pytest.StashKey[tuple[str, str]]()


def pytest_configure(config: pytest.Config) -> None:
    """Point a pytest-xdist worker at a new PostgreSQL database.

    Without this, two workers drop each other's tables, and can create the same extension at
    once, which fails even with IF NOT EXISTS. Redis needs no such split: tests that share it
    use key prefixes of their own.
    """
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    url = os.environ.get(POSTGRES_URL_ENV)
    if worker is None or not url or not service_reachable(url):
        return
    parts = urlsplit(url)
    # psycopg doesn't read the "+driver" that a database URL of an app may name.
    server_url = parts._replace(scheme=parts.scheme.partition("+")[0]).geturl()
    # The run's id keeps two runs on one server away from each other's databases.
    run = os.environ["PYTEST_XDIST_TESTRUNUID"][:8]
    # PostgreSQL cuts a name after 63 characters, which must not cut off the worker's number.
    name = f"{parts.path.lstrip('/')[:40]}_{run}_{worker}"
    try:
        _admin(server_url, "CREATE DATABASE {}", name)
    except psycopg.errors.InsufficientPrivilege as error:
        raise pytest.UsageError(
            f"Running tests with -n needs a PostgreSQL role in {POSTGRES_URL_ENV} that can create "
            "databases (ALTER ROLE ... CREATEDB). Without it, run them without -n."
        ) from error
    config.stash[_MADE] = (server_url, name)
    os.environ[POSTGRES_URL_ENV] = parts._replace(path=f"/{name}").geturl()


def pytest_unconfigure(config: pytest.Config) -> None:
    if made := config.stash.get(_MADE, None):
        server_url, name = made
        _admin(server_url, "DROP DATABASE IF EXISTS {} WITH (FORCE)", name)


def _admin(server_url: str, statement: LiteralString, name: str) -> None:
    with psycopg.connect(server_url, autocommit=True) as server:
        server.execute(sql.SQL(statement).format(sql.Identifier(name)))
