"""Cache: flexible() stale-while-revalidate, memo(), event-driven invalidation, locks."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

from kanban.caching import board_rev, board_summary, summary_key
from kanban.testing import (
    api,
    columns_of,
    json_headers,
    kanban_client,
    login,
    make_board,
    make_user,
)


async def test_summary_swr_then_event_invalidation_and_rev(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client, client.refresh_database():
        ada = await make_user(client)
        board = await make_board(client, ada)
        todo = (await columns_of(client, board))[0]
        await login(client, ada.email)
        bid = int(board.id or 0)

        async with client.scope():
            first = await board_summary(bid)
            assert first["cards"] == 0 and first["columns"][0]["name"] == "To do"
            await client.app.db.table("cards").insert(
                {
                    "board_id": bid,
                    "column_id": todo.id,
                    "title": "sneaky",
                    "version": 1,
                    "position": 0,
                    "created_at": "2026-01-01",
                    "updated_at": "2026-01-01",
                }
            )
            assert (await board_summary(bid))["cards"] == 0  # fresh window: served from cache

            client.travel(timedelta(seconds=31))  # stale: served, refreshed in background
            assert (await board_summary(bid))["cards"] == 0
            await client.app.cache.close()  # waits for the SWR refresh task
            assert (await board_summary(bid))["cards"] == 1

        # A card write goes through the event listener which forgets the key + bumps the rev.
        h = json_headers(client)
        async with client.scope():
            before = await board_rev(bid)
        (
            await client.post(
                api(board, "/cards"), json={"title": "x", "column_id": todo.id}, headers=h
            )
        ).assert_created()
        async with client.scope():
            assert await client.app.cache.has(summary_key(bid)) is False
            assert await board_rev(bid) == before + 1
            assert (await board_summary(bid))["cards"] == 2


async def test_memo_hits_store_once_per_unit_and_locks(tmp_path: Path) -> None:
    async with kanban_client(tmp_path) as client:
        cache = client.app.cache
        async with client.scope():
            await cache.put("k", 1)
            memo = cache.memo()
            assert await memo.get("k") == 1
            await cache.put("k", 2)  # bypass the memo layer
            assert await memo.get("k") == 1  # memoised for this unit of work
        async with client.scope():
            assert await cache.memo().get("k") == 2  # new unit → fresh read

            lock = cache.lock("job", seconds=5)
            assert await lock.acquire() is True
            assert await cache.lock("job", seconds=5).acquire() is False
            await lock.release()
            assert await cache.lock("job", seconds=5).acquire() is True
        await asyncio.sleep(0)
