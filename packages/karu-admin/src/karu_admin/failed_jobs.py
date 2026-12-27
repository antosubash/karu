"""The failed jobs of every queue connection together, and what its queues have to do."""

from __future__ import annotations

from datetime import UTC, datetime

from karu import require_app
from karu.queue import FailedJob, Failer, QueueCounts

__all__ = ["delete_all_failed", "keeping_connections", "newest_failed", "queue_counts"]

_LONG_AGO = datetime.min.replace(tzinfo=UTC)


def keeping_connections() -> list[str]:
    """Return the names of the connections that keep their failed jobs."""
    queue = require_app("karu_admin").queue
    return [name for name in queue.driver_names() if isinstance(queue.use(name), Failer)]


async def newest_failed(limit: int) -> tuple[list[tuple[str, FailedJob]], int]:
    """Return the newest failed jobs, each with its connection, and how many there are in all."""
    queue = require_app("karu_admin").queue
    found: list[tuple[str, FailedJob]] = []
    total = 0
    for name in keeping_connections():
        jobs = await queue.failed_jobs(limit=limit, connection=name)
        if {job.uuid for job in jobs} & {job.uuid for _name, job in found}:
            continue  # two connections can keep their failed jobs in the same place
        found += [(name, job) for job in jobs]
        total += await queue.failed_count(connection=name)
    found.sort(key=lambda pair: pair[1].failed_at or _LONG_AGO, reverse=True)
    return found[:limit], total


async def delete_all_failed() -> int:
    """Delete the failed jobs of every connection, and return how many there were."""
    queue = require_app("karu_admin").queue
    deleted = 0
    for name in keeping_connections():
        deleted += await queue.use(name).flush_failed()
    return deleted


async def queue_counts() -> tuple[list[tuple[str, str, QueueCounts]], list[str]]:
    """Return the connection, name and jobs of each queue, and the connections that can't tell."""
    queue = require_app("karu_admin").queue
    found: list[tuple[str, str, QueueCounts]] = []
    silent: list[str] = []
    for connection in queue.driver_names():
        if not callable(getattr(queue.use(connection), "counts", None)):
            silent.append(connection)
            continue
        counts = await queue.counts(connection=connection)
        found += [(connection, name, jobs) for name, jobs in sorted(counts.items())]
    return found, silent
