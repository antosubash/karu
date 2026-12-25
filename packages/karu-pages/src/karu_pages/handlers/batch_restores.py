"""Rolling back an entire snapshot batch (for example, undoing a full import)."""

from __future__ import annotations

from karu.auth import user
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response, redirect

from karu_pages.snapshots import SnapshotRestoreError, restore_batch
from karu_pages.urls import address


async def store(request: Request) -> Response:
    """Atomically roll back every page snapshot in the specified batch."""
    batch_id = str(request.path_params.get("batch", "")).strip()
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    try:
        report = await restore_batch(batch_id, actor_id=actor_id)
    except SnapshotRestoreError as exc:
        if request.expects_json():
            return json_response({"error": str(exc)}, status=422)
        request.session.flash("pages_error", str(exc))
        return redirect(address("snapshots.index"), status=303)

    if request.expects_json():
        return json_response(
            {
                "batch_id": report.batch_id,
                "restored": list(report.restored),
                "safety_batch_id": report.safety_batch_id,
            }
        )

    request.session.flash(
        "pages_status",
        _(
            "Rolled back %(count)d page(s) from batch %(batch)s.",
            count=len(report.restored),
            batch=report.batch_id,
        ),
    )
    return redirect(address("snapshots.index"), status=303)
