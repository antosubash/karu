"""Restoring a single content snapshot (with automatic pre-restore safety backup)."""

from __future__ import annotations

from karu import services_of
from karu.auth import user
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response, redirect
from karu_pages import render_blocks
from karu_pages.settings import Settings as PagesSettings

from karu_content.handlers.entry_blocks import _entry_record
from karu_content.snapshots import SnapshotRestoreError, restore_snapshot
from karu_content.urls import address, parse_positive_int64


async def store(request: Request) -> Response:
    """Restore one content snapshot and return refreshed Studio JSON or a redirect."""
    snapshot_id = parse_positive_int64(request, "snapshot", _("Snapshot not found."))

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    try:
        entry, safety = await restore_snapshot(snapshot_id, actor_id=actor_id)
    except SnapshotRestoreError as exc:
        if request.expects_json():
            return json_response({"error": str(exc)}, status=422)
        request.session.flash("content_error", str(exc))
        return redirect(address("snapshots.index"), status=303)

    if request.expects_json():
        pages_settings = services_of(PagesSettings)
        canvas_html = await render_blocks(
            entry.blocks or [],
            editing=True,
            registry=pages_settings.registry,
            locale=entry.locale,
        )
        return json_response(
            {
                **_entry_record(entry),
                "blocks": entry.blocks or [],
                "html": str(canvas_html),
                "safety_snapshot_id": safety.id if safety is not None else None,
            }
        )

    message = _("Restored '{title}' from snapshot #{id}.", title=entry.title, id=snapshot_id)
    if entry.is_published:
        message += " " + _("It is live: readers see this version now.")
    else:
        message += " " + _("It is a draft: publish to put it online.")
    request.session.flash("content_status", message)
    return redirect(address("entries.edit", entry.id), status=303)
