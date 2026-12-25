"""Console commands for inspecting and managing Karu durable workflows."""

from __future__ import annotations

from functools import partial
from typing import Any

import click

from karu._internal.json import encode_json_str
from karu._internal.scope import get_attr_without_masking
from karu.console._click import Duration, ValueOption
from karu.console.command import ConsoleContext
from karu.log.scrubber import scrub_value
from karu.workflow.types import (
    ACTIVE_STATUSES,
    TERMINAL_STATUSES,
    WorkflowError,
    WorkflowNotFoundError,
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
    params = (
        ValueOption(
            ["--status"],
            type=click.Choice(sorted(_VALID_STATUSES), case_sensitive=False),
            help="Only runs with this status.",
        ),
        ValueOption(
            ["--limit"],
            type=click.IntRange(min=1),
            default=50,
            show_default=True,
            help="Maximum number of runs to show.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        runs = await mgr.list_runs(status=c.params["status"], limit=c.params["limit"])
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
        headers = ("ID", "Workflow", "Status", "Waiting", "Updated")
        c.table(headers, rows, title="Workflow Runs", no_wrap_columns=("ID",))
        return 0


class WorkflowInspectCommand:
    """Inspect a workflow run's status, payload/result, and replay history."""

    name = "workflow:inspect"
    description = "Inspect a durable workflow run and its replay history."
    params = (click.Argument(["run_id"]),)

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        run_id: str = c.params["run_id"]
        try:
            run = await mgr.status(run_id)
            events = await mgr.history(run_id)
        except WorkflowNotFoundError as exc:
            c.error(str(exc))
            return 1

        shown = partial(scrub_value, extra_secret_keys=c.require_app().options.log_secret_keys)
        summary_rows = [
            ("ID", run.id),
            ("Workflow", run.name),
            ("Status", run.status),
            ("Parent", run.parent_run_id or "-"),
            ("Payload", encode_json_str(shown(run.payload))),
            ("Result", encode_json_str(shown(run.result)) if run.result is not None else "-"),
            ("Error", shown(run.error) or "-"),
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
                    "<hidden>" if ev.kind in _SECRET_EVENTS else shown(ev.payload_json),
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
    params = (click.Argument(["run_id"]),)

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        try:
            run = await mgr.cancel(c.params["run_id"])
        except WorkflowNotFoundError as exc:
            c.error(str(exc))
            return 1
        c.info(f"Workflow run {run.id} status is now {run.status}.")
        return 0


class WorkflowRetryCommand:
    """Retry a failed, cancelled, or stranded durable workflow run."""

    name = "workflow:retry"
    description = "Retry a failed, cancelled, or stranded durable workflow run."
    params = (click.Argument(["run_id"]),)

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        try:
            run = await mgr.retry(c.params["run_id"])
        except WorkflowError as exc:
            c.error(str(exc))
            return 1
        c.info(f"Workflow run {run.id} re-queued ({run.status}).")
        return 0


class WorkflowRecoverCommand:
    """Queue again the runs that lost their queue job."""

    name = "workflow:recover"
    description = "Queue again workflow runs that are overdue because their queue job was lost."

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
    params = (
        ValueOption(
            ["--hours", "older_than"],
            type=Duration("hours"),
            default="24",
            show_default=True,
            metavar="HOURS",
            help="Keep runs that finished less than this long ago.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        mgr = _get_manager(c)
        if mgr is None:
            return 1
        count = await mgr.prune(older_than=c.params["older_than"])
        c.info(f"Deleted {count} finished workflow run(s).")
        return 0
