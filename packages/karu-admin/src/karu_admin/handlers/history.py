"""Who changed what in the panel."""

from __future__ import annotations

from karu import db, services_of
from karu.auth import allows
from karu.i18n import gettext as _
from karu.web import Request, Response
from sqlalchemy import select

from karu_admin.display import key_from, text_of
from karu_admin.models import AdminChange
from karu_admin.pages import page
from karu_admin.settings import Settings
from karu_admin.urls import address

_PER_PAGE = 50
_LAST_PAGE = 10_000


async def index(request: Request) -> Response:
    """List the newest changes, with ``?section=&record=`` those of one record, and ``?page=``."""
    section = request.query_params.get("section", "").replace("\x00", "")
    record = request.query_params.get("record", "").replace("\x00", "")
    number = min(max(request.query_int("page", 1), 1), _LAST_PAGE)
    query = select(AdminChange).order_by(AdminChange.id.desc())
    if section and record:
        query = query.where(AdminChange.section == section, AdminChange.target == record)
    async with db.session(read_only=True) as session:
        query = query.limit(_PER_PAGE + 1).offset((number - 1) * _PER_PAGE)
        found = list(await session.scalars(query))
    sections = services_of(Settings).sections
    linked = {name for name, known in sections.items() if await allows(known.can_view)}
    asked = {"section": section, "record": record} if section and record else {}
    return await page(
        "history/index",
        {
            "tool": "history",
            "rows": [_row(change, linked) for change in found[:_PER_PAGE]],
            "only": key_from(record) if asked else "",
            "previous": _list_address(number - 1, asked) if number > 1 else "",
            "next": _list_address(number + 1, asked) if len(found) > _PER_PAGE else "",
        },
    )


def _row(change: AdminChange, linked: set[str]) -> dict[str, str]:
    known = change.section in linked
    return {
        "when": text_of(change.made_at),
        "who": change.user_name or _("A command"),
        "what": _action_text(change.action),
        "section": change.section or "",
        "target": key_from(change.target) if change.section else change.target,
        "url": address("records.show", change.section, change.target) if known else "",
        "fields": change.fields or "",
    }


def _action_text(action: str) -> str:
    match action:
        case "record.create":
            return _("Added a record")
        case "record.update":
            return _("Changed a record")
        case "record.delete":
            return _("Deleted a record")
        case "record.restore":
            return _("Restored a record")
        case "job.retry":
            return _("Ran a failed job again")
        case "job.delete":
            return _("Deleted a failed job")
        case "task.run":
            return _("Ran a scheduled task")
        case "workflow.retry":
            return _("Asked to continue a workflow run")
        case "workflow.cancel":
            return _("Asked to cancel a workflow run")
        case "feature.on":
            return _("Turned a feature flag on")
        case "feature.off":
            return _("Turned a feature flag off")
        case "feature.clear":
            return _("Gave a feature flag back to the app's rule")
        case "cache.clear":
            return _("Cleared a cache store")
        case "member.grant":
            return _("Let someone into the panel")
        case "member.revoke":
            return _("Shut someone out of the panel")
        case _:
            return action


def _list_address(number: int, asked: dict[str, str]) -> str:
    return address("history.index", **asked, page=number)
