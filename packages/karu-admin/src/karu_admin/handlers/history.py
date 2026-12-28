"""Who changed what in the panel."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from karu import db, services_of
from karu.auth import allows
from karu.i18n import gettext as _
from karu.web import Request, Response
from sqlalchemy import select

from karu_admin.display import key_from, text_of
from karu_admin.history import PAGES_SECTION
from karu_admin.models import AdminChange
from karu_admin.pages import page
from karu_admin.resources import Section
from karu_admin.settings import Settings
from karu_admin.titles import titles_of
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
    names = await _names(found[:_PER_PAGE], linked)
    only = key_from(record) if asked else ""
    return await page(
        "history/index",
        {
            "tool": "history",
            "rows": [_row(change, linked, names) for change in found[:_PER_PAGE]],
            "only": names.get((section, record), only) if asked else "",
            "previous": _list_address(number - 1, asked) if number > 1 else "",
            "next": _list_address(number + 1, asked) if len(found) > _PER_PAGE else "",
        },
    )


async def _names(changes: list[AdminChange], linked: set[str]) -> dict[tuple[str, str], str]:
    """Return the titles of the changed records that the panel shows, by section and target."""
    targets: dict[str, set[str]] = {}
    for change in changes:
        if change.section in linked:
            targets.setdefault(change.section, set()).add(change.target)
    names = {}
    for name, texts in targets.items():
        section = services_of(Settings).sections[name]
        keys = {text: _key_of(section, key_from(text)) for text in texts}
        titles = await titles_of(section, keys.values())
        names |= {(name, text): titles[key] for text, key in keys.items() if key in titles}
    return names


def _key_of(section: Section, text: str) -> Any:  # noqa: ANN401 - of any type
    """Return the key that an address writes, or None if the column can't hold it."""
    try:
        kind = section.key.type.python_type
        return kind(text) if issubclass(kind, int | str | UUID) else None
    except (ValueError, NotImplementedError):
        return None


def _row(
    change: AdminChange, linked: set[str], names: dict[tuple[str, str], str]
) -> dict[str, str]:
    if change.section and change.section.startswith(PAGES_SECTION):
        return _added_row(change)
    known = change.section in linked
    section = services_of(Settings).sections.get(change.section or "")
    labels = {f.name: _(f.label) for f in section.fields} if section else {}
    fields = change.fields.split(", ") if change.fields else []
    target = key_from(change.target) if change.section else change.target
    if change.section:
        target = names.get((change.section, change.target)) or f"#{target}"
    return {
        "when": text_of(change.made_at),
        "who": change.user_name or _("A command"),
        "what": _action_text(change.action),
        "section": _(section.label) if section else change.section or "",
        "target": target,
        "url": address("records.show", change.section, change.target) if known else "",
        "fields": ", ".join(labels.get(name, name) for name in fields),
    }


def _added_row(change: AdminChange) -> dict[str, str]:
    """Return the row of an entry that ``record_change()`` wrote. Its texts are the author's."""
    name = (change.section or "").removeprefix(PAGES_SECTION)
    added = services_of(Settings).pages.get(name)
    fields = change.fields.split(", ") if change.fields else []
    return {
        "when": text_of(change.made_at),
        "who": change.user_name or _("A command"),
        "what": _(change.action),
        "section": _(added.label) if added else name,
        "target": change.target,
        "url": "",
        "fields": ", ".join(_(field) for field in fields),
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
        case "job.retry_all":
            return _("Ran the failed jobs again")
        case "job.delete_all":
            return _("Deleted all failed jobs")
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
        case "setting.update":
            return _("Changed a runtime setting")
        case "setting.reset":
            return _("Reset a runtime setting to its default")
        case "cache.clear":
            return _("Cleared a cache store")
        case "member.setup":
            return _("Completed initial setup")
        case "member.grant":
            return _("Let someone into the panel")
        case "member.revoke":
            return _("Shut someone out of the panel")
        case _:
            return action


def _list_address(number: int, asked: dict[str, str]) -> str:
    return address("history.index", **asked, page=number)
