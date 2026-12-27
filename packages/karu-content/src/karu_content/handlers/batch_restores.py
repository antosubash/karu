"""Rolling back an entire content snapshot batch (for example, undoing a Markdown sync)."""

from __future__ import annotations

from karu.auth import user
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response, redirect

from karu_content.snapshots import SnapshotRestoreError, restore_batch
from karu_content.urls import address


async def store(request: Request) -> Response:
    """Atomically roll back every content snapshot in the specified batch."""
    batch_id = request.path_params.get("batch", "").strip()
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    try:
        report = await restore_batch(batch_id, actor_id=actor_id)
    except SnapshotRestoreError as exc:
        if request.expects_json():
            return json_response({"error": str(exc)}, status=422)
        request.session.flash("content_error", str(exc))
        return redirect(address("snapshots.index"), status=303)

    if request.expects_json():
        return json_response(
            {
                "batch_id": report.batch_id,
                "restored": list(report.restored),
                "safety_batch_id": report.safety_batch_id,
            }
        )

    message = _(
        "Rolled back {count} entry(s) from batch {batch}.",
        count=len(report.restored),
        batch=report.batch_id,
    )
    message += " " + _("Entries that were live still are, with the restored text.")
    request.session.flash("content_status", message)
    return redirect(address("snapshots.index"), status=303)
