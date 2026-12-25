"""Count the queries of a block, to find one query per row (N+1)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from karu.testing.refresh import _resolve_app_and_db

if TYPE_CHECKING:
    from karu.db import QueryEvent

__all__ = ["assert_query_count", "record_queries"]


@contextmanager
def record_queries(app_or_db: Any) -> Generator[list[QueryEvent]]:
    """Collect every query that the block sends through a ``TestClient``, an ``App`` or a ``DB``."""
    _, db = _resolve_app_and_db(app_or_db)
    queries: list[QueryEvent] = []
    listener = queries.append  # one object, to remove it by its identity
    db._listeners.append(listener)
    try:
        yield queries
    finally:
        db._listeners[:] = [other for other in db._listeners if other is not listener]


@contextmanager
def assert_query_count(app_or_db: Any, expected: int) -> Generator[list[QueryEvent]]:
    """Fail unless the block sends exactly ``expected`` queries. The error lists them."""
    with record_queries(app_or_db) as queries:
        yield queries
    if len(queries) != expected:
        sent = Counter(query.sql for query in queries)
        lines = "\n".join(f"{count} x {' '.join(sql.split())}" for sql, count in sent.most_common())
        raise AssertionError(f"Expected {expected} queries, but {len(queries)} were sent:\n{lines}")
