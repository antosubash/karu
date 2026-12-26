"""Publish and unpublish sub-resource handlers for content entries."""

from __future__ import annotations

from karu.auth import user
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response, redirect

from karu_content.publishing import publish_entry, unpublish_entry
from karu_content.urls import address, parse_positive_int64


async def store(request: Request) -> Response:
    """Publish a draft content entry immediately."""
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    public_url = await publish_entry(entry_id, actor_id=actor_id)
    if request.expects_json():
        return json_response(
            {
                "status": "published",
                "is_published": True,
                "has_unpublished_changes": False,
                "public_url": public_url,
            }
        )
    return redirect(address("entries.edit", entry_id), status=303)


async def destroy(request: Request) -> Response:
    """Return a published content entry to draft."""
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    await unpublish_entry(entry_id, actor_id=actor_id)
    if request.expects_json():
        return json_response(
            {
                "status": "draft",
                "is_published": False,
                "has_unpublished_changes": False,
                "public_url": "",
            }
        )
    return redirect(address("entries.edit", entry_id), status=303)
