"""Recover workflow runs that lost their queue job, and prune finished ones."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from karu.workflow.manager import WorkflowManager

__all__ = ["PRUNE_AFTER", "RECOVER_GRACE", "RECOVER_LIMIT", "prune_runs", "recover_runs"]

#: Runs that finished longer ago than this are deleted by ``workflow:prune``.
PRUNE_AFTER = timedelta(hours=24)
#: How long a run must be overdue before it counts as stranded rather than next in the queue.
RECOVER_GRACE = timedelta(seconds=60)
RECOVER_LIMIT = 1000


async def recover_runs(
    manager: WorkflowManager, *, grace: timedelta = RECOVER_GRACE, limit: int = RECOVER_LIMIT
) -> int:
    """Queue every stranded run again and return how many there were.

    A wake-up too many is harmless: only one worker can claim a run, finished steps replay, and a
    job that finds nothing to do ends without queueing another.
    """
    if grace < timedelta(0):
        raise ValueError("grace must not be negative.")
    now = manager._now()
    recovered = 0
    for run in await manager.store.list_stranded(overdue_since=now - grace, limit=limit):
        # Updating the run first keeps the next sweep from queueing it again right away.
        touched = await manager.store.transition_status(
            run.id,
            run.status,
            expected_statuses=(run.status,),
            lease_token=run.lease_token,
            now=now,
        )
        if touched is None:
            continue  # a worker got to it in the meantime
        await manager._enqueue(run.id, workflow_name=run.name, queue=run.queue)
        recovered += 1
    return recovered


async def prune_runs(manager: WorkflowManager, *, older_than: timedelta = PRUNE_AFTER) -> int:
    """Delete runs that finished longer than ``older_than`` ago and return how many.

    A child stays as long as its parent does, because the parent reads the child's result each
    time it replays.
    """
    if older_than < timedelta(0):
        raise ValueError("older_than must not be negative.")
    return await manager.store.prune_runs(finished_before=manager._now() - older_than)
