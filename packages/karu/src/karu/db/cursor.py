"""Cursor streaming helpers keeping DB and engine modules compact."""

from __future__ import annotations

import contextlib
import time
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from typing import Any

from karu.db.engine import coerce_sql, open_cursor_stream, stream_mappings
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
    """Open a streaming cursor bound to tx or a standalone connection."""
    if isinstance(sql, (str, RawExpr)):
        stmt, bound = coerce_sql(sql, params, db.dialect.name)
    else:
        stmt, bound = sql, dict(params or {})
    tx = db.active_tx()
    start, err = time.perf_counter(), None
    if tx is not None:
        try:
            async with tx.turn():
                with tx.operation_guard():
                    result = await tx.conn.stream(stmt, bound)
        except BaseException as exc:
            err = str(exc)
            db._raise_mapped(exc)
        try:
            yield stream_mappings(result)
        except BaseException as exc:
            err = str(exc)
            raise
        finally:
            db._emit(stmt, bound, start, is_write=False, is_replica=False, error=err)
        return
    (conn, result), is_replica = await db._open_with_replica_fallback(
        lambda eng: open_cursor_stream(eng, db.dialect.name, stmt, bound, retry_safe=retry_safe),
        force_writer=force_writer,
    )
    try:
        yield stream_mappings(result)
    except BaseException as exc:
        err = str(exc)
        raise
    finally:
        await conn.close()
        db._emit(stmt, bound, start, is_write=False, is_replica=is_replica, error=err)
