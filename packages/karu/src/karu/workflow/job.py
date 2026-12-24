"""The queue job that runs one turn of a workflow."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from karu._internal.scope import require_app, require_unit
from karu.queue.contracts import JobReleasedError

__all__ = ["QUEUE_TIMER_FIRST", "RunWorkflowJob"]

#: A timer at least this long is queued before its run is saved as waiting. A shorter one could
#: arrive while the run is still being saved, so it is queued afterwards.
QUEUE_TIMER_FIRST = timedelta(seconds=5)


@dataclass(slots=True)
class RunWorkflowJob:
    """Allowlisted JSON-only queue job driving one deterministic workflow turn."""

    __karu_job_name__ = "karu.workflow.run"
    after_commit = True
    # Each step has a timeout of its own, and the run's lease detects a dead worker. This only frees
    # a worker from a workflow that hangs outside its steps.
    timeout = 86400.0
    # For a store or queue that is briefly down: a workflow's own errors don't fail the job.
    tries = 10
    backoff = (1.0, 10.0, 60.0)

    run_id: str
    # The end of the sleep or timeout this job was queued for; None for every other wake-up.
    wake_at: str | None = None
    # Whether it was queued because a child ended, which the run may wait for next to a timer.
    child_ended: bool = False

    def to_payload(self) -> dict[str, Any]:
        return {"run_id": self.run_id, "wake_at": self.wake_at, "child_ended": self.child_ended}

    async def handle(self) -> None:
        app = require_app("karu.workflow.run")
        # Whoever woke the run up, such as the approver of a request, doesn't choose its language.
        require_unit("karu.workflow.run").locale = None
        if await self._has_nothing_to_do(app.workflows):
            return
        run = await app.workflows.run_once(self.run_id)
        if run is not None and run.status == "running":
            # Keep this wake-up until the lease is up: if the worker holding the run is dead, it is
            # the only one left.
            raise JobReleasedError(
                delay=app.workflows._seconds_until_free(run),
                reason=f"Workflow run {self.run_id} is held.",
            )

    async def _has_nothing_to_do(self, workflows: Any) -> bool:
        """Whether this wake-up came too early and the run's own timer job will still arrive.

        Running such a turn would queue another timer job, so every extra wake-up would add one
        that repeats at each later sleep.
        """
        if self.child_ended:
            return False
        run = await workflows.store.get_run(self.run_id)
        if run is None or run.status != "waiting" or run.wake_at is None:
            return False
        if run.wake_at - workflows._now() < QUEUE_TIMER_FIRST:
            return False  # due, or so short that its timer may not have been queued
        if self.wake_at is not None and datetime.fromisoformat(self.wake_at) == run.wake_at:
            return False  # this is the timer job, on a worker whose clock is ahead
        return run.waiting_signal is None or not await workflows.store.has_pending_signal(
            self.run_id, run.waiting_signal
        )
