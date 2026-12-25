"""The runs of the app's workflows, and what an admin can do about them."""

from __future__ import annotations

from typing import get_args

from karu import require_app
from karu.dates import now
from karu.errors import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect
from karu.workflow import (
    ACTIVE_STATUSES,
    WorkflowError,
    WorkflowManager,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowStatus,
)

from karu_admin.display import text_of
from karu_admin.pages import page
from karu_admin.privacy import json_without_secrets, without_secrets
from karu_admin.urls import address

_PER_PAGE = 50
_LAST_PAGE = 10_000
_STATUSES: tuple[WorkflowStatus, ...] = get_args(WorkflowStatus.__value__)


async def index(request: Request) -> Response:
    """List the newest runs, with ``?status=`` and ``?page=``."""
    asked = request.query_params.get("status", "")
    status = next((known for known in _STATUSES if known == asked), None)
    number = min(max(request.query_int("page", 1), 1), _LAST_PAGE)
    runs = await _manager().list_runs(
        status=status, limit=_PER_PAGE + 1, offset=(number - 1) * _PER_PAGE
    )
    return await page(
        "workflows/index",
        {
            "tool": "workflows",
            "rows": [_row(run) for run in runs[:_PER_PAGE]],
            "tabs": [
                {"label": _status_text(known), "url": _list_address(known), "open": known == status}
                for known in (None, *_STATUSES)
            ],
            "previous": _list_address(status, number - 1) if number > 1 else "",
            "next": _list_address(status, number + 1) if len(runs) > _PER_PAGE else "",
        },
    )


async def show(request: Request) -> Response:
    """Show one run with the steps that it recorded, but not what they returned."""
    run = await _find(request)
    ended_badly = run.status in ("failed", "cancelled")
    return await page(
        "workflows/show",
        {
            "tool": "workflows",
            "run": run,
            "row": _row(run),
            "created_at": text_of(run.created_at),
            "completed_at": text_of(run.completed_at),
            "payload": json_without_secrets(run.payload),
            "result": "" if run.result is None else json_without_secrets(run.result),
            "parent_url": address("workflows.show", run.parent_run_id) if run.parent_run_id else "",
            "events": [
                {"kind": event.kind, "key": event.key, "at": text_of(event.created_at)}
                for event in await _manager().history(run.id)
            ],
            "can_retry": ended_badly or run.is_abandoned(now()),
            "can_cancel": run.status in ACTIVE_STATUSES,
        },
    )


async def store(request: Request) -> Response:
    """Let a run that ended badly go on from the step that failed."""
    run = await _find(request)
    try:
        await _manager().retry(run.id)
    except WorkflowError as exc:
        problem = _("The run can't go on: {reason}", reason=str(exc))
        request.session.flash("admin_problem", problem)
    else:
        request.session.flash("admin_status", _("The run goes on from the step that failed."))
    return redirect(address("workflows.show", run.id), status=303)


async def destroy(request: Request) -> Response:
    """Cancel a run. Its record stays."""
    run = await _manager().cancel((await _find(request)).id)
    if run.status == "cancelled":
        request.session.flash("admin_status", _("The run is cancelled."))
    else:
        request.session.flash("admin_problem", _("The run had ended already."))
    return redirect(address("workflows.show", run.id), status=303)


def _row(run: WorkflowRun) -> dict[str, str]:
    waits_for = run.waiting_signal or text_of(run.wake_at)
    return {
        "url": address("workflows.show", run.id),
        "name": run.name,
        "status": _("Stopped halfway") if run.is_abandoned(now()) else _status_text(run.status),
        "waits_for": waits_for if run.status == "waiting" else "",
        "error": str(without_secrets(run.error or "")),
        "updated_at": text_of(run.updated_at),
    }


def _status_text(status: WorkflowStatus | None) -> str:
    match status:
        case None:
            return _("All")
        case "pending":
            return _("Queued")
        case "running":
            return _("Running")
        case "waiting":
            return _("Waiting")
        case "completed":
            return _("Done")
        case "failed":
            return _("Failed")
        case "cancelled":
            return _("Cancelled")


def _list_address(status: WorkflowStatus | None, number: int = 1) -> str:
    query = {"status": status or "", "page": str(number) if number > 1 else ""}
    return address("workflows.index", **{name: text for name, text in query.items() if text})


def _manager() -> WorkflowManager:
    return require_app("karu_admin").workflows


async def _find(request: Request) -> WorkflowRun:
    try:
        return await _manager().status(request.path_value("run"))
    except WorkflowNotFoundError:
        raise NotFoundError from None
