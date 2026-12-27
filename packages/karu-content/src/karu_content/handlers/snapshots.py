"""Snapshot history resource: ``index`` lists revisions/batches, ``store`` captures a snapshot."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.auth import user
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, json_response, redirect

from karu_content.handlers.entries import _studio_nav
from karu_content.models import ContentSnapshot
from karu_content.settings import Settings
from karu_content.snapshots import (
    SNAPSHOT_REASON_LABELS,
    create_snapshot,
    list_snapshots,
    serialize_snapshot,
    snapshot_all_entries,
    summarize_batches,
)
from karu_content.urls import address, parse_positive_int64

_MIN_INT64 = -(1 << 63)
_MAX_INT64 = (1 << 63) - 1


async def index(request: Request) -> Response:
    """List content snapshots (JSON for Page Builder History tab, HTML for Content Studio)."""
    raw_entry_id = request.query_params.get("entry_id", "").strip()
    entry_id: int | None = None
    if raw_entry_id:
        try:
            parsed_id = int(raw_entry_id)
            entry_id = parsed_id if _MIN_INT64 <= parsed_id <= _MAX_INT64 else -1
        except ValueError:
            entry_id = -1

    col_filter = request.query_params.get("collection", "").strip()
    slug_filter = request.query_params.get("slug", "").strip()
    batch_filter = request.query_params.get("batch", "").strip()

    if request.expects_json():
        snapshots = await list_snapshots(
            entry_id=entry_id,
            collection_slug=col_filter or None,
            slug=slug_filter or None,
            batch_id=batch_filter or None,
            limit=100,
        )
        return json_response({"snapshots": [_snapshot_payload(snap) for snap in snapshots]})

    settings = services_of(Settings)
    page_num = max(1, request.query_int("page", 1))
    stmt = sa.select(ContentSnapshot).order_by(
        ContentSnapshot.created_at.desc(),
        ContentSnapshot.id.desc(),
    )
    if entry_id is not None:
        stmt = stmt.where(ContentSnapshot.entry_id == entry_id)
    if col_filter:
        stmt = stmt.where(ContentSnapshot.collection_slug == col_filter)
    if slug_filter:
        stmt = stmt.where(ContentSnapshot.slug == slug_filter)
    if batch_filter:
        stmt = stmt.where(ContentSnapshot.batch_id == batch_filter)

    async with db.session(read_only=True) as session:
        paged = await orm.paginate(session, stmt, page=page_num, per_page=settings.per_page)

    snapshots = paged.items
    visible_batch_ids = [snap.batch_id for snap in snapshots if snap.batch_id]
    raw_batches = await summarize_batches(visible_batch_ids)
    batches = [
        {
            **item,
            "reason_label": _(SNAPSHOT_REASON_LABELS.get(item["reason"], item["reason"])),
        }
        for item in raw_batches
    ]
    rows = [
        {
            "snapshot": snap,
            "block_count": len(snap.blocks or ()),
            "reason_label": _(SNAPSHOT_REASON_LABELS.get(snap.reason, snap.reason)),
            "preview_url": address("snapshot_previews.show", snap.id),
        }
        for snap in snapshots
    ]
    return view(
        "content::studio/snapshots_index",
        {
            **_studio_nav(request, "snapshots"),
            "rows": rows,
            "confirm_restore": _restore_confirmation(),
            "batches": batches,
            "paginator": paged,
            "collection_filter": col_filter,
            "slug_filter": slug_filter,
            "batch_filter": batch_filter,
            "entry_id_filter": raw_entry_id,
        },
    )


async def store(request: Request) -> Response:
    """Capture a manual snapshot for one entry or all entries."""
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    note, collection_slug = await _read_note_and_collection(request)

    if "entry" in request.path_params:
        entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
        snap = await create_snapshot(entry_id, note=note, author_id=actor_id, reason="manual")
        if request.expects_json():
            return json_response({"snapshot": _snapshot_payload(snap)}, status=201)
        request.session.flash("content_status", _("Snapshot saved."))
        return redirect(address("entries.edit", entry_id), status=303)

    batch_id, snaps = await snapshot_all_entries(
        collection_slug=collection_slug or None,
        note=note or "Manual content snapshot",
        author_id=actor_id,
        reason="manual",
    )
    if request.expects_json():
        return json_response(
            {"batch_id": batch_id, "count": len(snaps)},
            status=201 if snaps else 200,
        )
    if batch_id is None:
        request.session.flash("content_status", _("There are no entries to snapshot yet."))
    else:
        request.session.flash(
            "content_status",
            _(
                "Saved {count} snapshot(s) under batch {batch}.",
                count=len(snaps),
                batch=batch_id,
            ),
        )
    return redirect(address("snapshots.index"), status=303)


def _restore_confirmation() -> str:
    return _(
        "Restore this snapshot? A live entry stays online and readers see this version at once. "
        "The entry is saved as it is now first."
    )


def _snapshot_payload(snap: ContentSnapshot) -> dict[str, Any]:
    data = serialize_snapshot(snap)
    data["reason_label"] = _(SNAPSHOT_REASON_LABELS.get(snap.reason, snap.reason))
    data["restore_url"] = address("restores.store", snap.id)
    data["restore_confirm"] = _restore_confirmation()
    data["preview_url"] = address("snapshot_previews.show", snap.id)
    return data


async def _read_note_and_collection(request: Request) -> tuple[str, str]:
    if request.expects_json():
        try:
            data = await request.json()
        except Exception:
            return "", ""
        if isinstance(data, dict):
            raw_note = data.get("note")
            raw_col = data.get("collection")
            return (
                raw_note.strip()[:255] if isinstance(raw_note, str) else "",
                raw_col.strip() if isinstance(raw_col, str) else "",
            )
        return "", ""
    form = await request.form()
    raw_form_note = form.get("note")
    raw_form_col = form.get("collection")
    return (
        raw_form_note.strip()[:255] if isinstance(raw_form_note, str) else "",
        raw_form_col.strip() if isinstance(raw_form_col, str) else "",
    )
