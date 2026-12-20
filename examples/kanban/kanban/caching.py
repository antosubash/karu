"""Shared (Redis) cache helpers: stale-while-revalidate board summaries and memoised revs."""

from __future__ import annotations

from typing import Any

from karu import require_app

SUMMARY_FRESH = 30.0
SUMMARY_STALE = 300.0


def summary_key(board_id: int) -> str:
    return f"board:{board_id}:summary"


def rev_key(board_id: int) -> str:
    return f"board:{board_id}:rev"


async def _load_summary(board_id: int) -> dict[str, Any]:
    db = require_app("kanban").db
    columns = await db.table("columns").where("board_id", board_id).order_by("position").get()
    counts = {
        row["column_id"]: row["n"]
        for row in await db.select(
            "SELECT column_id, COUNT(*) AS n FROM cards"
            " WHERE board_id = :b AND deleted_at IS NULL GROUP BY column_id",
            {"b": board_id},
        )
    }
    members = await db.table("board_user").where("board_id", board_id).count()
    return {
        "columns": [
            {"id": c["id"], "name": c["name"], "cards": int(counts.get(c["id"], 0))}
            for c in columns
        ],
        "cards": int(sum(counts.values())),
        "members": members,
    }


async def board_summary(board_id: int) -> dict[str, Any]:
    """SWR: served from Redis for 30s, refreshed in the background for the next 5 minutes."""
    result: dict[str, Any] = await require_app("kanban").cache.flexible(
        summary_key(board_id), SUMMARY_FRESH, SUMMARY_STALE, lambda: _load_summary(board_id)
    )
    return result


async def invalidate_board(board_id: int) -> None:
    """Drop the cached summary and bump the revision counter (visible on every node)."""
    cache = require_app("kanban").cache
    await cache.forget(summary_key(board_id))
    await cache.increment(rev_key(board_id))


async def board_rev(board_id: int) -> int:
    """Revision counter read through ``memo()``: one store hit per request/unit of work."""
    memo = require_app("kanban").cache.memo()
    value = await memo.get(rev_key(board_id), 0)
    return int(value or 0)
