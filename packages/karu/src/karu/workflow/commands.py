"""Console commands for inspecting and managing Karu durable workflows."""

from __future__ import annotations

from typing import Any, cast

from karu._internal.json import encode_json_str
from karu._internal.scope import get_attr_without_masking
from karu.console._args import duration_flag, flag_value, positional_args
from karu.console.command import ConsoleContext
from karu.workflow.types import (
    ACTIVE_STATUSES,
    TERMINAL_STATUSES,
    WorkflowError,
    WorkflowNotFoundError,
    WorkflowStatus,
)

__all__ = [
    "WorkflowCancelCommand",
    "WorkflowInspectCommand",
    "WorkflowListCommand",
    "WorkflowPruneCommand",
    "WorkflowRecoverCommand",
    "WorkflowRetryCommand",
]

_VALID_STATUSES = ACTIVE_STATUSES | TERMINAL_STATUSES
_SECRET_EVENTS = frozenset({"claim_token", "resume_url"})


def _get_manager(c: ConsoleContext) -> Any:
    mgr = get_attr_without_masking(c.app, "workflows") if c.app is not None else None
    if mgr is None:
        c.error("Workflow manager is not configured on this app.")
    return mgr


class WorkflowListCommand:
    """List durable workflow runs."""

    name = "workflow:list"
    description = "List durable workflow runs, optionally filtered by status."
    usage = "workflow:list [--status=<status>] [--limit=50]"

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        raw_status = flag_value(c.args, "--status")
        status_filter: WorkflowStatus | None = None
        if raw_status is not None:
            cleaned = raw_status.strip().lower()
            if cleaned not in _VALID_STATUSES:
                c.error(
                    f"Invalid workflow status {raw_status!r}; expected one of: "
                    f"{', '.join(sorted(_VALID_STATUSES))}."
                )
                return 1
            status_filter = cast(WorkflowStatus, cleaned)

        raw_limit = flag_value(c.args, "--limit")
        limit = 50
        if raw_limit is not None:
            try:
                limit = int(raw_limit)
            except ValueError:
                c.error(f"Invalid --limit value: {raw_limit!r}.")
                return 1
            if limit < 1:
                c.error("--limit must be >= 1.")
                return 1

        runs = await mgr.list_runs(status=status_filter, limit=limit)
        if not runs:
            c.info("No workflow runs found.")
            return 0
        rows = [
            (
                r.id,
                r.name,
                r.status,
                r.waiting_signal or (r.wake_at.isoformat() if r.wake_at else "-"),
                r.updated_at.isoformat(),
            )
            for r in runs
        ]
        c.table(("ID", "Workflow", "Status", "Waiting", "Updated"), rows, title="Workflow Runs")
        return 0


class WorkflowInspectCommand:
    """Inspect a workflow run's status, payload/result, and replay history."""

    name = "workflow:inspect"
    description = "Inspect a durable workflow run and its replay history."
    usage = "workflow:inspect <run_id>"

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        pos = positional_args(c.args)
        if not pos:
            c.error("Usage: workflow:inspect <run_id>")
            return 1
        run_id = pos[0]
        try:
            run = await mgr.status(run_id)
            events = await mgr.history(run_id)
        except WorkflowNotFoundError as exc:
            c.error(str(exc))
            return 1

        summary_rows = [
            ("ID", run.id),
            ("Workflow", run.name),
            ("Status", run.status),
            ("Parent", run.parent_run_id or "-"),
            ("Payload", encode_json_str(run.payload)),
            ("Result", encode_json_str(run.result) if run.result is not None else "-"),
            ("Error", run.error or "-"),
            ("Waiting Signal", run.waiting_signal or "-"),
            ("Wake At", run.wake_at.isoformat() if run.wake_at else "-"),
            ("Created At", run.created_at.isoformat()),
            ("Updated At", run.updated_at.isoformat()),
            ("Completed At", run.completed_at.isoformat() if run.completed_at else "-"),
        ]
        c.table(("Field", "Value"), summary_rows, title=f"Workflow Run {run.id}")
        if events:
            event_rows = [
                (
                    str(ev.seq),
                    ev.kind,
                    ev.key,
                    # Whoever has the token or link can resume the run.
                    "<hidden>" if ev.kind in _SECRET_EVENTS else ev.payload_json,
                    ev.created_at.isoformat(),
                )
                for ev in events
            ]
            c.table(("Seq", "Kind", "Key", "Payload", "Created"), event_rows, title="History")
        return 0


class WorkflowCancelCommand:
    """Cancel an active durable workflow run."""

    name = "workflow:cancel"
    description = "Cancel an active durable workflow run."
    usage = "workflow:cancel <run_id>"

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        pos = positional_args(c.args)
        if not pos:
            c.error("Usage: workflow:cancel <run_id>")
            return 1
        try:
            run = await mgr.cancel(pos[0])
        except WorkflowNotFoundError as exc:
            c.error(str(exc))
            return 1
        c.info(f"Workflow run {run.id} status is now {run.status}.")
        return 0


class WorkflowRetryCommand:
    """Retry a failed, cancelled, or stranded durable workflow run."""

    name = "workflow:retry"
    description = "Retry a failed, cancelled, or stranded durable workflow run."
    usage = "workflow:retry <run_id>"

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        pos = positional_args(c.args)
        if not pos:
            c.error("Usage: workflow:retry <run_id>")
            return 1
        try:
            run = await mgr.retry(pos[0])
        except WorkflowError as exc:
            c.error(str(exc))
            return 1
        c.info(f"Workflow run {run.id} re-queued ({run.status}).")
        return 0


class WorkflowRecoverCommand:
    """Queue again the runs that lost their queue job."""

    name = "workflow:recover"
    description = "Queue again workflow runs that are overdue because their queue job was lost."
    usage = "workflow:recover"

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        count = await mgr.recover()
        c.info(f"Re-queued {count} workflow run(s).")
        return 0


class WorkflowPruneCommand:
    """Delete finished runs with their history and signals."""

    name = "workflow:prune"
    description = "Delete workflow runs that finished more than 24 hours ago."
    usage = "workflow:prune [--hours=24]"

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        try:
            older_than = duration_flag(c.args, "--hours", "hours", default="24")
        except ValueError as exc:
            c.error(str(exc))
            return 1
        count = await mgr.prune(older_than=older_than)
        c.info(f"Deleted {count} finished workflow run(s).")
        return 0
