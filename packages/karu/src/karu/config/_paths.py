"""Anchor relative file paths in configuration (SQLite URLs) at the application root."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

__all__ = ["DB_URL_SCHEMES", "anchor_sqlite_url", "display_db_url", "unsupported_db_scheme"]

DB_URL_SCHEMES = frozenset(
    {"postgresql", "postgres", "postgresql+psycopg", "sqlite", "sqlite+aiosqlite"}
)

_SQLITE_URL_RE = re.compile(r"^(sqlite(?:\+\w+)?:///)([^?]*)(\?.*)?$")


def anchor_sqlite_url(url: str, root: Path | None) -> str:
    """Resolve a relative SQLite file path in ``url`` against ``root``.

    ``sqlite+aiosqlite:///storage/app.db`` names a path relative to the *app*, not the
    process's current directory, so cron jobs and supervisors started elsewhere open the
    same database. Absolute paths, ``:memory:`` and ``file:`` URIs are returned unchanged.
    """
    if root is None:
        return url
    match = _SQLITE_URL_RE.match(url)
    if match is None:
        return url
    prefix, path, query = match.group(1), match.group(2), match.group(3) or ""
    if not path or path.startswith(("/", ":memory:", "file:")):
        return url
    return f"{prefix}{(root / path).as_posix()}{query}"


def unsupported_db_scheme(url: str) -> str | None:
    """The scheme of ``url`` when no Karu dialect handles it (checked without SQLAlchemy)."""
    scheme, sep, _ = url.strip().partition("://")
    return None if not scheme or (sep and scheme in DB_URL_SCHEMES) else scheme


def display_db_url(url: str) -> str:
    """A database URL safe to print: the password (if any) is replaced with ``***``."""
    parts = urlsplit(url)
    if parts.password is None:
        return url
    host = parts.hostname or ""
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    netloc = f"{parts.username}:***@{host}" if parts.username else f"***@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
