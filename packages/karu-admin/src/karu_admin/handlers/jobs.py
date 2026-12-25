"""The jobs that failed for good, with what an admin can do about them."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from karu import require_app
from karu.errors import NotFoundError
from karu.i18n import gettext as _
from karu.log import scrub_value
from karu.queue import FailedJob, Failer, QueueError, QueueManager
from karu.web import Request, Response, redirect

from karu_admin.display import text_of
from karu_admin.pages import page
from karu_admin.urls import address

_LIST_LENGTH = 100
_LONG_AGO = datetime.min.replace(tzinfo=UTC)
# Pydantic quotes the start and the end of what it was given in its errors.
_QUOTED_INPUT = re.compile(r"input_value=.*(?=, input_type=)")


async def index(_request: Request) -> Response:
    """List the newest failed jobs of every connection that stores them."""
    queue = _queue()
    names = [name for name in queue.driver_names() if isinstance(queue.use(name), Failer)]
    found: list[tuple[str, FailedJob]] = []
    total = 0
    for name in names:
        jobs = await queue.failed_jobs(limit=_LIST_LENGTH, connection=name)
        if {job.uuid for job in jobs} & {job.uuid for _name, job in found}:
            continue  # two connections can keep their failed jobs in the same place
        found += [(name, job) for job in jobs]
        total += await queue.failed_count(connection=name)
    found.sort(key=lambda pair: pair[1].failed_at or _LONG_AGO, reverse=True)
    rows = [
        {
            "url": address("jobs.show", name, job.uuid),
            "name": job.job_name,
            "queue": job.queue,
            "error": _error_text(job, job.error).splitlines()[0],
            "failed_at": text_of(job.failed_at),
        }
        for name, job in found[:_LIST_LENGTH]
    ]
    default = queue.default_connection
    forgets = default if default not in names else ""
    return await page(
        "jobs/index", {"tool": "jobs", "rows": rows, "total": total, "forgets": forgets}
    )


async def show(request: Request) -> Response:
    """Show one failed job with its arguments and its traceback, without the secrets in them."""
    connection, job = await _find(request)
    return await page(
        "jobs/show",
        {
            "tool": "jobs",
            "job": job,
            "failed_at": text_of(job.failed_at),
            "arguments": None if _is_karus_own(job) else _as_text(job.arguments),
            "exception": _error_text(job, job.exception),
            "retry_url": address("jobs.store", connection, job.uuid),
            "forget_url": address("jobs.destroy", connection, job.uuid),
        },
    )


async def store(request: Request) -> Response:
    """Put the job on its queue again."""
    connection, job = await _find(request)
    try:
        await _queue().retry_failed(job.uuid, connection=connection)
    except QueueError as exc:
        problem = _("The job can't run again: {reason}", reason=str(exc))
        request.session.flash("admin_problem", problem)
    else:
        request.session.flash("admin_status", _("The job is back on its queue."))
    return redirect(address("jobs.index"), status=303)


async def destroy(request: Request) -> Response:
    """Delete the record of the failure."""
    connection, job = await _find(request)
    if not await _queue().forget_failed(job.uuid, connection=connection):
        raise NotFoundError
    request.session.flash("admin_status", _("The failed job is deleted."))
    return redirect(address("jobs.index"), status=303)


def _is_karus_own(job: FailedJob) -> bool:
    """Tell whether Karu made the job, such as a queued mail, which can have private links in it."""
    return job.job_name.startswith("karu.")


def _error_text(job: FailedJob, text: str) -> str:
    if _is_karus_own(job):
        text = _QUOTED_INPUT.sub("input_value=…", text)
    return str(_scrub(text))


def _as_text(arguments: Mapping[str, Any]) -> str:
    return json.dumps(_scrub(dict(arguments)), indent=2, ensure_ascii=False)


def _scrub(value: Any) -> Any:  # noqa: ANN401 - whatever a job was given
    """Leave out what the app's log leaves out."""
    return scrub_value(value, extra_secret_keys=require_app("karu_admin").options.log_secret_keys)


def _queue() -> QueueManager:
    return require_app("karu_admin").queue


async def _find(request: Request) -> tuple[str, FailedJob]:
    """Return the failed job in the address, with the connection that stores it."""
    connection = request.path_value("connection")
    if connection not in _queue().driver_names():
        raise NotFoundError
    job = await _queue().find_failed(request.path_value("job"), connection=connection)
    if job is None:
        raise NotFoundError
    return connection, job
