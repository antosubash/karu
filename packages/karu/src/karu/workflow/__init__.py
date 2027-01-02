"""Karu durable replayable workflows: deterministic steps, timers, signals, and children."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from karu._internal.scope import require_app
from karu.workflow.commands import (
    WorkflowCancelCommand,
    WorkflowInspectCommand,
    WorkflowListCommand,
    WorkflowPruneCommand,
    WorkflowRecoverCommand,
    WorkflowRetryCommand,
)
from karu.workflow.engine import WorkflowContext
from karu.workflow.events import RunCancelled, RunCompleted, RunFailed
from karu.workflow.inbox import Inbox
from karu.workflow.links import resume_routes
from karu.workflow.manager import RunWorkflowJob, WorkflowManager
from karu.workflow.store import (
    DatabaseWorkflowStore,
    MemoryWorkflowStore,
    WorkflowStore,
    create_workflow_tables,
    workflows_migration,
)
from karu.workflow.tokens import ClaimTokenPayload, ResumeLinkPayload
from karu.workflow.types import (
    ACTIVE_STATUSES,
    TERMINAL_STATUSES,
    FatalStepError,
    InvalidClaimTokenError,
    RunFilter,
    RunSummary,
    StepFailedError,
    Workflow,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowEvent,
    WorkflowLeaseLostError,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowStatus,
    WorkflowTimeoutError,
    fatal,
    workflow_name_of,
)

__all__ = [
    "ACTIVE_STATUSES",
    "TERMINAL_STATUSES",
    "ClaimTokenPayload",
    "DatabaseWorkflowStore",
    "FatalStepError",
    "Inbox",
    "InvalidClaimTokenError",
    "MemoryWorkflowStore",
    "ResumeLinkPayload",
    "RunCancelled",
    "RunCompleted",
    "RunFailed",
    "RunFilter",
    "RunSummary",
    "RunWorkflowJob",
    "StepFailedError",
    "Workflow",
    "WorkflowCancelCommand",
    "WorkflowCancelledError",
    "WorkflowContext",
    "WorkflowError",
    "WorkflowEvent",
    "WorkflowInspectCommand",
    "WorkflowLeaseLostError",
    "WorkflowListCommand",
    "WorkflowManager",
    "WorkflowNotFoundError",
    "WorkflowPruneCommand",
    "WorkflowRecoverCommand",
    "WorkflowRetryCommand",
    "WorkflowRun",
    "WorkflowStatus",
    "WorkflowStore",
    "WorkflowTimeoutError",
    "cancel",
    "count_runs",
    "create_workflow_tables",
    "fatal",
    "history",
    "list_runs",
    "resume_routes",
    "resume_with_link",
    "resume_with_token",
    "retry",
    "runs",
    "signal",
    "start",
    "status",
    "verify_claim_token",
    "workflow_name_of",
    "workflows_migration",
]


async def start(
    workflow_cls_or_name: type[Any] | str,
    payload: Mapping[str, Any] | None = None,
    *,
    run_id: str | None = None,
    queue: str | None = None,
) -> str:
    """Start a registered workflow on the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.start")
    rid: str = await app.workflows.start(workflow_cls_or_name, payload, run_id=run_id, queue=queue)
    return rid


async def signal(run_id: str, name: str, payload: Any = None) -> None:
    """Send an external signal to ``run_id`` on the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.signal")
    await app.workflows.signal(run_id, name, payload)


async def cancel(run_id: str, reason: str | None = None) -> WorkflowRun:
    """Cancel ``run_id`` on the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.cancel")
    run: WorkflowRun = await app.workflows.cancel(run_id, reason=reason)
    return run


async def retry(run_id: str) -> WorkflowRun:
    """Retry a failed, cancelled, or stranded run on the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.retry")
    run: WorkflowRun = await app.workflows.retry(run_id)
    return run


async def status(run_id: str) -> WorkflowRun:
    """Return the current ``WorkflowRun`` status from the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.status")
    run: WorkflowRun = await app.workflows.status(run_id)
    return run


async def list_runs(
    *,
    workflow_name: str | None = None,
    status: WorkflowStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[WorkflowRun]:
    """List workflow runs from the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.list_runs")
    runs_list: list[WorkflowRun] = await app.workflows.list_runs(
        workflow_name=workflow_name, status=status, limit=limit, offset=offset
    )
    return runs_list


async def count_runs(
    *,
    workflow_name: str | None = None,
    status: WorkflowStatus | None = None,
    updated_since: datetime | None = None,
) -> int:
    """Count the active App's workflow runs, optionally those changed since a time.

    A time without a zone is in UTC.
    """
    app = require_app("karu.workflow.count_runs")
    count: int = await app.workflows.count_runs(
        workflow_name=workflow_name, status=status, updated_since=updated_since
    )
    return count


async def runs(filter: RunFilter | None = None) -> list[RunSummary]:
    """Query workflow run summaries from the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.runs")
    summaries: list[RunSummary] = await app.workflows.runs(filter)
    return summaries


def verify_claim_token(token: str) -> ClaimTokenPayload:
    """Verify a signed workflow resume claim token on the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.verify_claim_token")
    claims: ClaimTokenPayload = app.workflows.verify_claim_token(token)
    return claims


async def resume_with_token(token: str, payload: Any = None) -> WorkflowRun:
    """Verify ``token`` and resume the bound workflow on the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.resume_with_token")
    run: WorkflowRun = await app.workflows.resume_with_token(token, payload)
    return run


async def resume_with_link(token: str) -> WorkflowRun:
    """Deliver the value of a ``ctx.resume_url()`` link, for a confirmation page of your own."""
    app = require_app("karu.workflow.resume_with_link")
    run: WorkflowRun = await app.workflows.resume_with_link(token)
    return run


async def history(run_id: str) -> list[WorkflowEvent]:
    """Return the replay history for ``run_id`` from the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.history")
    events: list[WorkflowEvent] = await app.workflows.history(run_id)
    return events
