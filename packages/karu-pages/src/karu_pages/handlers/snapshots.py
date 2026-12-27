"""Snapshot history resource: ``index`` lists revisions/batches, ``store`` captures a snapshot."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.auth import user
from karu.i18n import gettext as _
from karu.i18n import ngettext
from karu.view import view
from karu.web import Request, Response, json_response, redirect

from karu_pages.models import PageSnapshot
from karu_pages.restore_policy import batch_confirmation, restore_confirmation
from karu_pages.settings import Settings
from karu_pages.snapshots import (
    SNAPSHOT_REASON_LABELS,
    create_snapshot,
    list_snapshots,
    serialize_snapshot,
    snapshot_all_pages,
    summarize_batches,
)
from karu_pages.urls import address, admin_path, parse_positive_int64

_MIN_INT64 = -(1 << 63)
_MAX_INT64 = (1 << 63) - 1


async def index(request: Request) -> Response:
    """List page snapshots (JSON for the Studio History tab, paginated HTML for Snapshots page)."""
    raw_page_id = request.query_params.get("page_id", "").strip()
    page_id: int | None = None
    if raw_page_id:
        try:
            parsed_id = int(raw_page_id)
            page_id = parsed_id if _MIN_INT64 <= parsed_id <= _MAX_INT64 else -1
        except ValueError:
            page_id = -1

    slug_filter = request.query_params.get("slug", "").strip()
    batch_filter = request.query_params.get("batch", "").strip()

    if request.expects_json():
        snapshots = await list_snapshots(
            page_id=page_id,
            slug=slug_filter or None,
            batch_id=batch_filter or None,
            limit=100,
        )
        return json_response(
            {"snapshots": [_snapshot_payload(snap) for snap in snapshots]},
        )

    settings = services_of(Settings)
    page_num = max(1, request.query_int("page", 1))
    stmt = sa.select(PageSnapshot).order_by(
        PageSnapshot.created_at.desc(),
        PageSnapshot.id.desc(),
    )
    if page_id is not None:
        stmt = stmt.where(PageSnapshot.page_id == page_id)
    if slug_filter:
        stmt = stmt.where(PageSnapshot.slug == slug_filter)
    if batch_filter:
        stmt = stmt.where(PageSnapshot.batch_id == batch_filter)

    async with db.session(read_only=True) as session:
        paged = await orm.paginate(session, stmt, page=page_num, per_page=settings.per_page)

    snapshots = paged.items
    visible_batch_ids = [snap.batch_id for snap in snapshots if snap.batch_id]
    raw_batches = await summarize_batches(visible_batch_ids)
    batches = [
        {
            **entry,
            "reason_label": _(SNAPSHOT_REASON_LABELS.get(entry["reason"], entry["reason"])),
            "confirm": batch_confirmation(entry["count"]),
        }
        for entry in raw_batches
    ]
    rows = [
        {
            "snapshot": snap,
            "block_count": len(snap.blocks or ()),
            "confirm": restore_confirmation(snap.status, snap.published_title),
            "reason_label": _(SNAPSHOT_REASON_LABELS.get(snap.reason, snap.reason)),
            "preview_url": address("snapshot_previews.show", snap.id),
        }
        for snap in snapshots
    ]
    return view(
        "pages::snapshots",
        {
            "rows": rows,
            "batches": batches,
            "paginator": paged,
            "slug_filter": slug_filter,
            "batch_filter": batch_filter,
            "admin_path": admin_path(request),
        },
    )


async def store(request: Request) -> Response:
    """Capture a manual snapshot for one page (or all pages when called without a page ID)."""
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    note = await _read_note(request)

    if "page" in request.path_params:
        page_id = parse_positive_int64(request, "page", "Page was not found.")
        snap = await create_snapshot(page_id, note=note, author_id=actor_id, reason="manual")
        if request.expects_json():
            return json_response({"snapshot": _snapshot_payload(snap)}, status=201)
        request.session.flash("pages_status", _("Snapshot saved."))
        return redirect(address("edit", page_id), status=303)

    batch_id, snaps = await snapshot_all_pages(
        note=note or "Manual full-site snapshot",
        author_id=actor_id,
        reason="manual",
    )
    if request.expects_json():
        return json_response(
            {"batch_id": batch_id, "count": len(snaps)},
            status=201 if snaps else 200,
        )
    if batch_id is None:
        request.session.flash("pages_status", _("There are no pages to snapshot yet."))
    else:
        request.session.flash(
            "pages_status",
            ngettext("Saved a snapshot of {n} page.", "Saved snapshots of {n} pages.", len(snaps)),
        )
    return redirect(address("snapshots.index"), status=303)


def _snapshot_payload(snap: PageSnapshot) -> dict[str, Any]:
    data = serialize_snapshot(snap)
    data["reason_label"] = _(SNAPSHOT_REASON_LABELS.get(snap.reason, snap.reason))
    data["restore_url"] = address("restores.store", snap.id)
    data["restore_confirm"] = restore_confirmation(snap.status, snap.published_title)
    data["preview_url"] = address("snapshot_previews.show", snap.id)
    return data


async def _read_note(request: Request) -> str:
    if request.expects_json():
        try:
            data = await request.json()
        except Exception:
            return ""
        if isinstance(data, dict):
            raw_note = data.get("note")
            return raw_note.strip()[:255] if isinstance(raw_note, str) else ""
        return ""
    form = await request.form()
    raw_form_note = form.get("note")
    return raw_form_note.strip()[:255] if isinstance(raw_form_note, str) else ""
