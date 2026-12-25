"""Live-service test helpers: skip (with a clear reason) when Redis/Postgres is unreachable."""

from __future__ import annotations

import contextlib
import errno
import os
import socket
import uuid
from collections.abc import AsyncGenerator
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlsplit, urlunparse

__all__ = [
    "POSTGRES_URL_ENV",
    "REDIS_URL_ENV",
    "is_connection_refused",
    "postgres_schema",
    "require_postgres",
    "require_redis",
    "require_service",
    "service_reachable",
    "with_pg_search_path",
]

REDIS_URL_ENV = "KARU_TEST_REDIS_URL"
POSTGRES_URL_ENV = "KARU_TEST_POSTGRES_URL"

_DEFAULT_PORTS = {"redis": 6379, "rediss": 6379, "postgresql": 5432, "postgres": 5432}
_REFUSED_MARKERS = ("connection refused", "connect call failed", "errno 111", "could not connect")


def service_reachable(url: str, *, timeout: float = 1.0) -> bool:
    """Return True if a TCP connection to the URL's host:port succeeds within ``timeout``."""
    parts = urlsplit(url)
    scheme = parts.scheme.split("+", 1)[0]
    port = parts.port or _DEFAULT_PORTS.get(scheme)
    if port is None:
        return True  # unknown scheme: cannot probe, let the test decide
    try:
        with socket.create_connection((parts.hostname or "127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def require_service(name: str, env_var: str, default: str | None = None) -> str:
    """Return the live-service URL from ``env_var`` (or ``default``); ``pytest.skip`` otherwise."""
    import pytest

    url = os.environ.get(env_var) or default
    if not url:
        pytest.skip(f"{name} test skipped: set {env_var} to a reachable {name} URL.")
    if not service_reachable(url):
        pytest.skip(f"{name} unreachable at {url!r}: start it or point {env_var} at a live one.")
    return url


def require_redis(default: str | None = None) -> str:
    """Return ``$KARU_TEST_REDIS_URL`` or skip the test if unset/unreachable."""
    return require_service("Redis", REDIS_URL_ENV, default)


def require_postgres(default: str | None = None) -> str:
    """Return ``$KARU_TEST_POSTGRES_URL`` or skip the test if unset/unreachable."""
    return require_service("Postgres", POSTGRES_URL_ENV, default)


def with_pg_search_path(pg_url: str, schema_name: str) -> str:
    """Append ``-csearch_path=<schema_name>,public`` to a Postgres URL's ``options`` param."""
    parsed = urlparse(pg_url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing = params.get("options", "").strip()
    opt = f"-csearch_path={schema_name},public"
    params["options"] = f"{existing} {opt}".strip() if existing else opt
    return urlunparse(parsed._replace(query=urlencode(params, quote_via=quote)))


@contextlib.asynccontextmanager
async def postgres_schema() -> AsyncGenerator[str]:
    """Create an empty schema in ``$KARU_TEST_POSTGRES_URL``, yield its URL and drop it afterwards.

    Tests that run at the same time don't see each other's tables. Skips the test like
    ``require_postgres()``.
    """
    from karu._internal.json import SecretStr
    from karu.config.models import DatabaseConfig
    from karu.db import open_db

    pg_url = require_postgres()
    schema_name = f"karu_t_{uuid.uuid4().hex[:12]}"
    admin = open_db(DatabaseConfig(url=SecretStr(pg_url)))
    schema_created = False
    try:
        await admin.exec(f'CREATE SCHEMA "{schema_name}"')
        schema_created = True
        yield with_pg_search_path(pg_url, schema_name)
    finally:
        try:
            if schema_created:
                await admin.exec(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
        finally:
            await admin.close()


def is_connection_refused(exc: BaseException | None) -> bool:
    """True if ``exc`` (or anything in its cause/context chain) is a refused connection."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ConnectionRefusedError) or (
            isinstance(exc, OSError) and exc.errno == errno.ECONNREFUSED
        ):
            return True
        text = str(exc).lower()
        if any(marker in text for marker in _REFUSED_MARKERS) and type(exc).__name__ in {
            "OperationalError",
            "ConnectionError",
            "DBError",
            "ConnectionLostError",
        }:
            return True
        exc = exc.__cause__ or exc.__context__
    return False
