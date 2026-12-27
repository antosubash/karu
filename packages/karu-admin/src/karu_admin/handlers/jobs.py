"""The jobs that failed for good, with what an admin can do about them."""

from __future__ import annotations

import time

from karu import require_app
from karu.errors import NotFoundError
from karu.i18n import gettext as _
from karu.i18n import ngettext
from karu.queue import FailedJob, QueueError, QueueManager
from karu.web import Request, Response, redirect

from karu_admin.display import text_of
from karu_admin.failed_jobs import (
    delete_all_failed,
    keeping_connections,
    newest_failed,
    queue_counts,
)
from karu_admin.history import remember
from karu_admin.pages import page
from karu_admin.privacy import json_without_secrets
from karu_admin.urls import address

_LIST_LENGTH = 100
# What one click on "Run all again" does at most, so that the request ends in time.
_RETRY_BATCH = 1000
_RETRY_SECONDS = 10.0


async def index(_request: Request) -> Response:
    """List the newest failed jobs of every connection that stores them."""
    found, total = await newest_failed(_LIST_LENGTH)
    rows = [
        {
            "url": address("jobs.show", name, job.uuid),
            "name": job.job_name,
            "queue": job.queue,
            "error": _shown(job).error.splitlines()[0],
            "failed_at": text_of(job.failed_at),
        }
        for name, job in found
    ]
    default = _queue().default_connection
    forgets = default if default not in keeping_connections() else ""
    queues, silent = await queue_counts()
    return await page(
        "jobs/index",
        {
            "tool": "jobs",
            "queues": queues,
            "silent": ", ".join(silent),
            "rows": rows,
            "total": total,
            "forgets": forgets,
            "retry_url": address("jobs.store_all"),
            "forget_url": address("jobs.destroy_all"),
        },
    )


async def show(request: Request) -> Response:
    """Show one failed job with its arguments and its traceback, without the secrets in them."""
    connection, stored = await _find(request)
    job = _shown(stored)
    return await page(
        "jobs/show",
        {
            "tool": "jobs",
            "job": job,
            "error": job.error,
            "failed_at": text_of(job.failed_at),
            "arguments": None if job.is_from_karu else json_without_secrets(job.arguments),
            "exception": job.exception,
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
        await remember("job.retry", _name_of(job))
        request.session.flash("admin_status", _("The job is back on its queue."))
    return redirect(address("jobs.index"), status=303)


async def destroy(request: Request) -> Response:
    """Delete the record of the failure."""
    connection, job = await _find(request)
    if not await _queue().forget_failed(job.uuid, connection=connection):
        raise NotFoundError
    await remember("job.delete", _name_of(job))
    request.session.flash("admin_status", _("The failed job is deleted."))
    return redirect(address("jobs.index"), status=303)


async def store_all(request: Request) -> Response:
    """Put the failed jobs on their queues again, as many as one request can."""
    found, _total = await newest_failed(_RETRY_BATCH)
    await remember("job.retry_all", "")
    until = time.monotonic() + _RETRY_SECONDS
    queued, problem = 0, ""
    for connection, job in reversed(found):  # the oldest first, as they were queued
        if time.monotonic() > until:
            break
        try:
            await _queue().retry_failed(job.uuid, connection=connection)
        except QueueError as exc:
            problem = problem or str(exc)
        except Exception as exc:  # the queue doesn't answer, so the others would fail too
            await require_app("karu_admin").error_reporter.report(exc, phase="admin.jobs")
            problem = type(exc).__name__
            break
        else:
            queued += 1
    _jobs, left = await newest_failed(1)
    text = ngettext("{n} job is back on its queue.", "{n} jobs are back on their queues.", queued)
    if left:
        text += " " + ngettext("{n} failed job is left.", "{n} failed jobs are left.", left)
    request.session.flash("admin_status", text)
    if problem:
        problem = _("Some jobs can't run again. The first reason: {reason}", reason=problem)
        request.session.flash("admin_problem", problem)
    return redirect(address("jobs.index"), status=303)


async def destroy_all(request: Request) -> Response:
    """Delete the records of all failures."""
    await remember("job.delete_all", "")
    count = await delete_all_failed()
    text = ngettext("{n} failed job is deleted.", "{n} failed jobs are deleted.", count)
    request.session.flash("admin_status", text)
    return redirect(address("jobs.index"), status=303)


def _name_of(job: FailedJob) -> str:
    return f"{job.job_name} {job.uuid}"


def _shown(job: FailedJob) -> FailedJob:
    return job.without_secrets(require_app("karu_admin").options.log_secret_keys)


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
