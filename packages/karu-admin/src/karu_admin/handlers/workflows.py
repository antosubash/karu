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

from karu_admin.display import key_from, key_text, text_of
from karu_admin.history import remember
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
            "parent_url": _run_address("show", run.parent_run_id) if run.parent_run_id else "",
            "events": [
                {
                    "kind": _event_text(event.kind),
                    "key": without_secrets(event.key),
                    "at": text_of(event.created_at),
                }
                for event in await _manager().history(run.id)
            ],
            "retry_url": _run_address("store", run.id) if _can_retry(run) else "",
            "cancel_url": _run_address("destroy", run.id) if run.status in ACTIVE_STATUSES else "",
        },
    )


async def store(request: Request) -> Response:
    """Let a run go on: from the step that failed, or from where its worker or its job got lost."""
    run = await _find(request)
    # Before the action, which can fail halfway: the entry says what was asked.
    await remember("workflow.retry", f"{run.name} {run.id}")
    try:
        await _manager().retry(run.id)
    except WorkflowError as exc:
        problem = _("The run can't continue: {reason}", reason=str(exc))
        request.session.flash("admin_problem", problem)
    except Exception as exc:
        problem = _("The queue didn't answer. If the run is queued below, continue it again later.")
        await _report_queue(request, exc, problem)
    else:
        request.session.flash("admin_status", _("The run is queued to continue."))
    return redirect(_run_address("show", run.id), status=303)


async def destroy(request: Request) -> Response:
    """Cancel a run. Its record stays."""
    run = await _find(request)
    await remember("workflow.cancel", f"{run.name} {run.id}")
    try:
        run = await _manager().cancel(run.id)
    except Exception as exc:
        problem = _(
            "The queue didn't answer. If the run is cancelled below, only the run that waits for "
            "it, if any, has to be continued later."
        )
        await _report_queue(request, exc, problem)
    else:
        if run.status == "cancelled":
            request.session.flash("admin_status", _("The run is cancelled."))
        else:
            request.session.flash("admin_problem", _("The run had ended already."))
    return redirect(_run_address("show", run.id), status=303)


async def _report_queue(request: Request, exc: Exception, problem: str) -> None:
    """Report an error that came after the change was saved, and tell the admin what is left."""
    await require_app("karu_admin").error_reporter.report(exc, phase="admin.workflows")
    request.session.flash("admin_problem", problem)


def _event_text(kind: str) -> str:
    """Say what a step of the history was. One that is only for developers keeps its name."""
    texts = {
        "step": _("Step done"),
        "step_failed": _("Step failed"),
        "sleep": _("Started waiting"),
        "signal": _("Signal received"),
        "signal_deadline": _("Started waiting for a signal"),
        "signal_timeout": _("No signal in time"),
        "child": _("Run started"),
        "child_failed": _("Started run failed"),
        "run_failed": _("Run failed"),
        "retried": _("Continued"),
    }
    return texts.get(kind, kind)


def _row(run: WorkflowRun) -> dict[str, str]:
    waits_for = without_secrets(run.waiting_signal) or text_of(run.wake_at)
    return {
        "url": _run_address("show", run.id),
        "name": run.name,
        "status": _("Stopped halfway") if run.is_abandoned(now()) else _status_text(run.status),
        "waits_for": waits_for if run.status == "waiting" else "",
        "error": str(without_secrets(run.error or "")),
        "updated_at": text_of(run.updated_at),
    }


def _can_retry(run: WorkflowRun) -> bool:
    return run.status != "completed" and not run.is_held(now())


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


def _run_address(action: str, run_id: str) -> str:
    return address(f"workflows.{action}", key_text(run_id))


def _manager() -> WorkflowManager:
    manager = require_app("karu_admin").workflows
    if not manager.registered_workflows():
        raise NotFoundError  # the app may not have the tables either
    return manager


async def _find(request: Request) -> WorkflowRun:
    try:
        return await _manager().status(key_from(request.path_value("run")))
    except WorkflowNotFoundError:
        raise NotFoundError from None
