"""The failed jobs of every queue connection together, and what its queues have to do."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime

from karu import require_app
from karu.queue import FailedJob, Failer, QueueCounts

__all__ = ["delete_all_failed", "keeping_connections", "newest_failed", "queue_counts"]

_LONG_AGO = datetime.min.replace(tzinfo=UTC)


def keeping_connections() -> list[str]:
    """Return the names of the connections that keep their failed jobs."""
    queue = require_app("karu_admin").queue
    return [name for name in queue.driver_names() if isinstance(queue.use(name), Failer)]


@contextmanager
def _unless_away(connection: str, away: dict[str, Exception] | None) -> Generator[None]:
    """Note in ``away`` why ``connection`` didn't answer. Without ``away``, let the error out."""
    try:
        yield
    except Exception as exc:
        if away is None:
            raise
        away[connection] = exc


async def newest_failed(
    limit: int, away: dict[str, Exception] | None = None
) -> tuple[list[tuple[str, FailedJob]], int]:
    """Return the newest failed jobs, each with its connection, and how many there are in all.

    With ``away``, a connection that doesn't answer is left out and noted there.
    """
    queue = require_app("karu_admin").queue
    found: list[tuple[str, FailedJob]] = []
    total = 0
    for name in keeping_connections():
        if away and name in away:
            continue  # asking again would only wait for it again
        with _unless_away(name, away):
            jobs = await queue.failed_jobs(limit=limit, connection=name)
            if {job.uuid for job in jobs} & {job.uuid for _name, job in found}:
                continue  # two connections can keep their failed jobs in the same place
            count = await queue.failed_count(connection=name)
            found += [(name, job) for job in jobs]
            total += count
    found.sort(key=lambda pair: pair[1].failed_at or _LONG_AGO, reverse=True)
    return found[:limit], total


async def delete_all_failed(away: dict[str, Exception]) -> int:
    """Delete the failed jobs of every connection that answers, and return how many there were."""
    queue = require_app("karu_admin").queue
    deleted = 0
    for name in keeping_connections():
        with _unless_away(name, away):
            deleted += await queue.use(name).flush_failed()
    return deleted


async def queue_counts(
    away: dict[str, Exception],
) -> tuple[list[tuple[str, str, QueueCounts]], list[str]]:
    """Return the connection, name and jobs of each queue, and the connections that can't tell."""
    queue = require_app("karu_admin").queue
    found: list[tuple[str, str, QueueCounts]] = []
    silent: list[str] = []
    for connection in queue.driver_names():
        if not callable(getattr(queue.use(connection), "counts", None)):
            silent.append(connection)
            continue
        with _unless_away(connection, away):
            counts = await queue.counts(connection=connection)
            found += [(connection, name, jobs) for name, jobs in sorted(counts.items())]
    return found, silent
