"""Events sent when a workflow run ends."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from karu._internal.scope import _find_reporter, after_commit
from karu.workflow.types import WorkflowRun

__all__ = ["RunCancelled", "RunCompleted", "RunFailed", "announce_end", "once_committed"]

_logger = logging.getLogger("karu.workflow")


@dataclass(frozen=True, slots=True)
class RunCompleted:
    """Dispatched when a workflow run returns its result."""

    run_id: str
    workflow_name: str
    duration_ms: float | None = None


@dataclass(frozen=True, slots=True)
class RunFailed:
    """Dispatched when a workflow run fails."""

    run_id: str
    workflow_name: str
    error: str
    duration_ms: float | None = None


@dataclass(frozen=True, slots=True)
class RunCancelled:
    """Dispatched when a workflow run is cancelled, by ``cancel()`` or because its child was."""

    run_id: str
    workflow_name: str
    reason: str | None = None
    duration_ms: float | None = None


def _duration_ms(run: WorkflowRun) -> float | None:
    if run.completed_at is None:
        return None
    elapsed = (run.completed_at - run.created_at).total_seconds() * 1000.0
    return round(max(0.0, elapsed), 2)


def _event_for(run: WorkflowRun) -> RunCompleted | RunFailed | RunCancelled:
    duration_ms = _duration_ms(run)
    if run.status == "completed":
        return RunCompleted(run.id, run.name, duration_ms=duration_ms)
    if run.status == "failed":
        return RunFailed(run.id, run.name, run.error or "", duration_ms=duration_ms)
    return RunCancelled(run.id, run.name, run.error, duration_ms=duration_ms)


async def once_committed(fn: Callable[[], Awaitable[None]]) -> None:
    """Await ``fn`` now, or leave it to the open transaction to run after its commit."""
    pending = after_commit(fn)
    if inspect.isawaitable(pending):
        await pending


async def announce_end(events: Any, run: WorkflowRun, *, app: Any = None) -> None:
    """Send the event for a run that just ended, once an open transaction commits.

    The run has already ended, so a listener that raises is reported instead of failing the turn.
    """
    if events is None:
        return

    async def _send() -> None:
        try:
            sent = events.dispatch(_event_for(run))
            if inspect.isawaitable(sent):
                await sent
        except Exception as exc:
            reporter = _find_reporter(app) if app is not None else None
            if reporter is None:
                _logger.exception("A listener failed for workflow run %s.", run.id)
            else:
                await reporter.report(exc, phase="workflow.event", run_id=run.id)

    await once_committed(_send)
