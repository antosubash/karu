"""In-process helpers: drain queues with a real ``Worker`` and read rows."""

from __future__ import annotations

import asyncio
from typing import Any

from karu import db
from karu.queue import Worker
from karu.testing import TestClient

ALL_QUEUES = ("frames", "assemble", "notify", "probe", "default")


async def drain(
    client: TestClient,
    *,
    connection: str = "memory",
    queues: tuple[str, ...] = ALL_QUEUES,
    rounds: int = 12,
    pause: float = 0.25,
) -> int:
    """Run workers until nothing is runnable (delayed retries get a few extra rounds)."""
    total = 0
    for _ in range(rounds):
        worker = Worker(
            client.app.queue,
            queues=queues,
            connection=connection,
            stop_when_empty=True,
            concurrency=1,
        )
        did = await worker.run()
        total += did
        if did == 0:
            await asyncio.sleep(pause)
            pending = sum(
                [await client.app.queue.pending_count(q, connection=connection) for q in queues]
            )
            if pending == 0:
                break
    return total


async def rows(client: TestClient, table: str, **where: Any) -> list[dict[str, Any]]:
    async with client.scope():
        query = db.table(table)
        for key, value in where.items():
            query = query.where(key, value)
        return await query.use_writer().get()
