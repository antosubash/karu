"""Anchor relative file paths in configuration (SQLite URLs) at the application root."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

__all__ = ["DB_URL_SCHEMES", "anchor_sqlite_url", "db_url_problem", "display_db_url"]

# URL scheme -> (async SQLAlchemy driver scheme, dialect name). Kept here, away from karu.db,
# so that startup can check a URL without importing SQLAlchemy.
DB_URL_SCHEMES = {
    "postgresql": ("postgresql+psycopg", "postgresql"),
    "postgres": ("postgresql+psycopg", "postgresql"),
    "postgresql+psycopg": ("postgresql+psycopg", "postgresql"),
    "sqlite": ("sqlite+aiosqlite", "sqlite"),
    "sqlite+aiosqlite": ("sqlite+aiosqlite", "sqlite"),
}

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


def db_url_problem(url: str) -> str | None:
    """What is wrong with ``url`` and what to use, safe to print; ``None`` when nothing is."""
    scheme, sep, _ = url.strip().partition("://")
    if not scheme or (sep and scheme in DB_URL_SCHEMES):
        return None
    advice = "Use sqlite:// or postgresql://."
    if not sep:
        return f"value (not a URL). {advice}"  # it may hold a password: don't show it
    if scheme in {"postgresql+asyncpg", "postgres+asyncpg"}:
        advice = (
            "Karu's postgres extra uses psycopg: use 'postgresql://' or 'postgresql+psycopg://'."
        )
    return f"scheme: {scheme!r}. {advice}"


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
