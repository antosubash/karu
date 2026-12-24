"""Cursor streaming helpers keeping DB and engine modules compact."""

from __future__ import annotations

import contextlib
import time
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from typing import Any, cast

from karu.db.engine import coerce_sql, open_cursor_stream, stream_mappings
from karu.db.tx import get_pinned_conn, pinned_statement
from karu.db.types import RawExpr

__all__ = ["open_db_cursor"]


@contextlib.asynccontextmanager
async def open_db_cursor(
    db: Any,
    sql: str | RawExpr | Any,
    params: Mapping[str, Any] | None = None,
    *,
    force_writer: bool = False,
    retry_safe: bool = False,
) -> AsyncGenerator[AsyncIterator[dict[str, Any]]]:
    """Open a streaming cursor bound to tx, pinned connection, or standalone engine."""
    stmt, bound = (
        coerce_sql(sql, params) if isinstance(sql, (str, RawExpr)) else (sql, dict(params or {}))
    )
    tx, pinned = db.active_tx(), get_pinned_conn(db.identity)
    start, err = time.perf_counter(), None
    if tx is not None or pinned is not None:
        async with contextlib.AsyncExitStack() as stack:
            try:
                if tx is not None:
                    async with tx.operation_guard():
                        result = await tx.conn.stream(stmt, bound)
                else:
                    conn = await stack.enter_async_context(pinned_statement(cast(Any, pinned)))
                    result = await conn.stream(stmt, bound)
            except BaseException as exc:
                err = str(exc)
                db._raise_mapped(exc, only_db=True)
            try:
                yield stream_mappings(result)
            except BaseException as exc:
                err = str(exc)
                raise
            finally:
                db._emit(str(stmt), bound, start, is_write=False, is_replica=False, error=err)
        return
    engine, is_replica = db._select_engine(is_write=False, force_writer=force_writer)
    conn, result = await open_cursor_stream(
        engine, db.dialect.name, stmt, bound, retry_safe=retry_safe
    )
    try:
        yield stream_mappings(result)
    except BaseException as exc:
        err = str(exc)
        raise
    finally:
        await conn.close()
        db._emit(str(stmt), bound, start, is_write=False, is_replica=is_replica, error=err)
