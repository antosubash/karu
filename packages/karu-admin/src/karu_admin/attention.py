"""What an admin should look at now, for the first page of the panel."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta

from karu import App, require_app
from karu.dates import now
from karu.i18n import gettext as _
from karu.i18n import ngettext

from karu_admin.failed_jobs import newest_failed
from karu_admin.task_runs import is_late, last_runs, task_id
from karu_admin.urls import address

__all__ = ["Problem", "find_problems"]

_TIMEOUT = 3.0
_RECENT = timedelta(days=7)
_PATIENCE = timedelta(minutes=5)
_BATCH = 100


@dataclass(frozen=True, slots=True)
class Problem:
    """One line for the admin, and the page that says more."""

    text: str
    url: str = ""


async def find_problems() -> list[Problem]:
    """Ask every part of the app. One that doesn't answer is a problem too, and hides no other."""
    app = require_app("karu_admin")
    checks: list[tuple[str, Callable[[App], Awaitable[list[Problem]]]]] = [
        (_("the migrations"), _migrations),
        (_("the cache"), _cache),
        (_("the queues"), _queues),
        (_("the failed jobs"), _failed_jobs),
        (_("the schedule"), _schedule),
        (_("the workflows"), _workflows),
    ]
    problems: list[Problem] = []
    for name, check in checks:
        try:
            async with asyncio.timeout(_TIMEOUT):
                problems += await check(app)
        except Exception as exc:
            await app.error_reporter.report(exc, phase="admin.overview")
            reason = type(exc).__name__
            text = _(
                "Could not check {name} ({reason}). The log says more.", name=name, reason=reason
            )
            problems.append(Problem(text))
    return problems


async def _migrations(app: App) -> list[Problem]:
    waiting = [found for found in await app.migrator().status() if not found.ran]
    if not waiting:
        return []
    text = ngettext(
        "{n} migration has not run. Run the migrate command.",
        "{n} migrations have not run. Run the migrate command.",
        len(waiting),
    )
    return [Problem(text)]


async def _cache(app: App) -> list[Problem]:
    for name in app.cache.stores():
        await app.cache.use(name).get("karu_admin:overview")
    return []


async def _queues(app: App) -> list[Problem]:
    waiting: set[str] = set()
    for connection in app.queue.driver_names():
        since = await app.queue.waiting_since(connection=connection)
        waiting |= {queue for queue, start in since.items() if start < now() - _PATIENCE}
    if not waiting:
        return []
    text = ngettext(
        "Jobs have waited for more than 5 minutes on {n} queue: {names}. Is queue:work running?",
        "Jobs have waited for more than 5 minutes on {n} queues: {names}. Is queue:work running?",
        len(waiting),
        names=", ".join(sorted(waiting)),
    )
    return [Problem(text)]


async def _failed_jobs(_app: App) -> list[Problem]:
    _jobs, total = await newest_failed(1)
    if not total:
        return []
    return [Problem(ngettext("{n} failed job", "{n} failed jobs", total), address("jobs.index"))]


async def _schedule(app: App) -> list[Problem]:
    page = address("schedule.index")
    runs = await last_runs()
    ran = [(task, run) for task in app.schedule.tasks if (run := runs.get(task_id(task)))]
    late = sum(is_late(task, run) for task, run in ran)
    failed = sum(run.status == "failed" for _task, run in ran)
    unknown = len(app.schedule.unknown_targets(app))
    problems: list[Problem] = []
    if late:
        text = ngettext(
            "{n} scheduled task is late. Is schedule:work running?",
            "{n} scheduled tasks are late. Is schedule:work running?",
            late,
        )
        problems.append(Problem(text, page))
    if failed:
        text = ngettext(
            "The last run of {n} scheduled task failed.",
            "The last runs of {n} scheduled tasks failed.",
            failed,
        )
        problems.append(Problem(text, page))
    if unknown:
        text = ngettext(
            "{n} scheduled task names something that the app doesn't have.",
            "{n} scheduled tasks name something that the app doesn't have.",
            unknown,
        )
        problems.append(Problem(text, page))
    return problems


async def _workflows(app: App) -> list[Problem]:
    manager = app.workflows
    if not manager.registered_workflows():
        return []
    problems: list[Problem] = []
    if failed := await manager.count_runs(status="failed", updated_since=now() - _RECENT):
        text = ngettext(
            "{n} workflow run failed in the last 7 days.",
            "{n} workflow runs failed in the last 7 days.",
            failed,
        )
        problems.append(Problem(text, address("workflows.index") + "?status=failed"))
    if await _has_abandoned_runs(app):
        text = _("Some workflow runs lost their worker halfway. Is workflow:recover scheduled?")
        problems.append(Problem(text, address("workflows.index") + "?status=running"))
    return problems


async def _has_abandoned_runs(app: App) -> bool:
    """Look at every run that is marked as running, which are about as many as there are workers."""
    offset = 0
    while runs := await app.workflows.list_runs(status="running", limit=_BATCH, offset=offset):
        if any(run.is_abandoned(now()) for run in runs):
            return True
        offset += _BATCH
    return False
