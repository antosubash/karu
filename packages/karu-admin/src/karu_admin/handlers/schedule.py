"""The scheduled tasks: when each runs, how its last run went, and running it now."""

from __future__ import annotations

from collections import Counter
from datetime import UTC

from karu import require_app
from karu.background import background
from karu.dates import now
from karu.errors import NotFoundError
from karu.i18n import gettext as _
from karu.schedule import ScheduledTask
from karu.web import Request, Response, redirect

from karu_admin.display import text_of
from karu_admin.history import remember
from karu_admin.models import AdminTaskRun
from karu_admin.pages import page
from karu_admin.privacy import without_secrets
from karu_admin.task_runs import is_late, last_runs, task_id
from karu_admin.urls import address

_SECOND_PRESS = 10.0


async def index(_request: Request) -> Response:
    """List the tasks in the order of the schedule."""
    app = require_app("karu_admin")
    runs = await last_runs()
    keys = Counter(task_id(task) for task in app.schedule.tasks)
    rows: list[dict[str, object]] = []
    problems = [without_secrets(text) for text in app.schedule.unknown_targets(app)]
    for task in app.schedule.tasks:
        key = task_id(task)
        run = runs.get(key)
        rows.append(
            {
                "name": without_secrets(task.display_name()),
                "description": task.description_text,
                "cron": task.expr,
                "timezone": str(task.tz) if task.tz is not UTC else "",
                "filters": ", ".join(task.filter_labels),
                "next": text_of(task.next_due(now())) or _("Never"),
                "run": run,
                "status": _status_text(run),
                "started_at": text_of(run.started_at) if run else "",
                "succeeded_at": text_of(run.succeeded_at) if run else "",
                "late": run is not None and is_late(task, run),
                # Tasks of the same name can't be told apart.
                "run_url": address("schedule.store", key) if keys[key] == 1 else "",
            }
        )
    return await page("schedule/index", {"tool": "schedule", "rows": rows, "problems": problems})


async def store(request: Request) -> Response:
    """Run a task in the background, whether or not it is due."""
    app = require_app("karu_admin")
    key = request.path_value("task")
    task = _find(key)
    if await app.cache.add(f"karu_admin:run_task:{key}", 1, ttl=_SECOND_PRESS):
        await remember("task.run", str(without_secrets(task.display_name())))
        background(lambda: app.schedule.run_task(app, task))
        message = _("The task has started. Load this page again to see how it went.")
        request.session.flash("admin_status", message)
    else:
        request.session.flash("admin_problem", _("Someone just started this task."))
    return redirect(address("schedule.index"), status=303)


def _find(key: str) -> ScheduledTask:
    tasks = require_app("karu_admin").schedule.tasks
    found = [task for task in tasks if task_id(task) == key]
    if len(found) != 1:
        raise NotFoundError
    return found[0]


def _status_text(run: AdminTaskRun | None) -> str:
    match run.status if run else "":
        case "running":
            return _("Running since")
        case "done":
            return _("Done")
        case "failed":
            return _("Failed")
        case _:
            return _("No run yet")
