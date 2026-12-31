"""Field-level ORM audit log browser for operators."""

from __future__ import annotations

from typing import Any

from karu import require_app
from karu.audit import VALID_AUDIT_ACTIONS, AuditEntry
from karu.i18n import gettext as _
from karu.web import Request, Response

from karu_admin.display import text_of
from karu_admin.pages import page
from karu_admin.urls import address

_PER_PAGE = 50
_LAST_PAGE = 10_000


async def index(request: Request) -> Response:
    """List ORM audit entries with optional entity, action, user, and request filters."""
    entity_type = _clean_query(request, "entity_type")
    entity_id = _clean_query(request, "entity_id")
    action = _clean_query(request, "action")
    if action and action not in VALID_AUDIT_ACTIONS:
        action = ""
    user_id = _clean_query(request, "user_id")
    request_id = _clean_query(request, "request_id")
    number = min(max(request.query_int("page", 1), 1), _LAST_PAGE)

    manager = require_app("karu_admin").audit
    enabled = manager.is_enabled()
    found: list[AuditEntry] = []
    if enabled:
        found = await manager.list(
            entity_type=entity_type or None,
            entity_id=entity_id or None,
            action=action or None,
            user_id=user_id or None,
            request_id=request_id or None,
            limit=_PER_PAGE + 1,
            offset=(number - 1) * _PER_PAGE,
        )

    filters = {
        key: value
        for key, value in (
            ("entity_type", entity_type),
            ("entity_id", entity_id),
            ("action", action),
            ("user_id", user_id),
            ("request_id", request_id),
        )
        if value
    }
    return await page(
        "audit/index",
        {
            "tool": "audit",
            "enabled": enabled,
            "rows": [_row(entry) for entry in found[:_PER_PAGE]],
            "filters": {
                "entity_type": entity_type,
                "entity_id": entity_id,
                "action": action,
                "user_id": user_id,
                "request_id": request_id,
            },
            "has_filters": bool(filters),
            "actions": [
                ("create", _("Created")),
                ("update", _("Updated")),
                ("soft_delete", _("Soft deleted")),
                ("restore", _("Restored")),
                ("delete", _("Deleted")),
            ],
            "previous": _list_address(number - 1, filters) if number > 1 else "",
            "next": _list_address(number + 1, filters) if len(found) > _PER_PAGE else "",
        },
    )


def _clean_query(request: Request, name: str) -> str:
    return request.query_params.get(name, "").replace("\x00", "").strip()


def _row(entry: AuditEntry) -> dict[str, Any]:
    return {
        "when": text_of(entry.created_at),
        "who": entry.user_id or _("System"),
        "action": _action_label(entry.action),
        "entity_type": entry.entity_type,
        "entity_id": entry.entity_id,
        "request_id": entry.request_id or "",
        "diffs": [
            {
                "field": field_name,
                "old": _format_value(diff.get("old")),
                "new": _format_value(diff.get("new")),
            }
            for field_name, diff in entry.changes.items()
        ],
    }


def _action_label(action: str) -> str:
    match action:
        case "create":
            return _("Created")
        case "update":
            return _("Updated")
        case "soft_delete":
            return _("Soft deleted")
        case "restore":
            return _("Restored")
        case "delete":
            return _("Deleted")
        case _:
            return action


def _format_value(value: Any) -> str:  # noqa: ANN401
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _list_address(number: int, filters: dict[str, str]) -> str:
    return address("audit.index", **filters, page=number)
