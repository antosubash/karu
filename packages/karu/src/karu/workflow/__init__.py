"""Karu durable replayable workflows: deterministic steps, timers, signals, and children."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu._internal.scope import require_app
from karu.workflow.commands import (
    WorkflowCancelCommand,
    WorkflowInspectCommand,
    WorkflowListCommand,
    WorkflowRetryCommand,
)
from karu.workflow.engine import WorkflowContext
from karu.workflow.manager import RunWorkflowJob, WorkflowManager
from karu.workflow.store import (
    DatabaseWorkflowStore,
    MemoryWorkflowStore,
    WorkflowStore,
    create_workflow_tables,
    workflows_migration,
)
from karu.workflow.types import (
    ACTIVE_STATUSES,
    TERMINAL_STATUSES,
    Workflow,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowEvent,
    WorkflowLeaseLostError,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowStatus,
    WorkflowTimeoutError,
    workflow_name_of,
)

__all__ = [
    "ACTIVE_STATUSES",
    "TERMINAL_STATUSES",
    "DatabaseWorkflowStore",
    "MemoryWorkflowStore",
    "RunWorkflowJob",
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
    "WorkflowRetryCommand",
    "WorkflowRun",
    "WorkflowStatus",
    "WorkflowStore",
    "WorkflowTimeoutError",
    "cancel",
    "create_workflow_tables",
    "history",
    "list_runs",
    "retry",
    "signal",
    "start",
    "status",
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


async def cancel(run_id: str) -> WorkflowRun:
    """Cancel ``run_id`` on the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.cancel")
    run: WorkflowRun = await app.workflows.cancel(run_id)
    return run


async def retry(run_id: str) -> WorkflowRun:
    """Retry a failed or cancelled run on the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.retry")
    run: WorkflowRun = await app.workflows.retry(run_id)
    return run


async def status(run_id: str) -> WorkflowRun:
    """Return the current ``WorkflowRun`` status from the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.status")
    run: WorkflowRun = await app.workflows.status(run_id)
    return run


async def list_runs(*, status: WorkflowStatus | None = None, limit: int = 50) -> list[WorkflowRun]:
    """List workflow runs from the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.list_runs")
    runs: list[WorkflowRun] = await app.workflows.list_runs(status=status, limit=limit)
    return runs


async def history(run_id: str) -> list[WorkflowEvent]:
    """Return the replay history for ``run_id`` from the active App's ``WorkflowManager``."""
    app = require_app("karu.workflow.history")
    events: list[WorkflowEvent] = await app.workflows.history(run_id)
    return events
