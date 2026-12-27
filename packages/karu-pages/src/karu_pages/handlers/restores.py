"""Restoring a single page snapshot (with automatic pre-restore safety backup)."""

from __future__ import annotations

from karu import services_of
from karu.auth import user
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response, redirect

from karu_pages.navigation import format_chrome_ref
from karu_pages.renderer import render_blocks
from karu_pages.restoring import (
    SnapshotRestoreError,
    restore_snapshot,
)
from karu_pages.scheduling import format_instant
from karu_pages.settings import Settings
from karu_pages.urls import address, page_public_url, parse_positive_int64


async def store(request: Request) -> Response:
    """Restore one snapshot and return either refreshed Studio JSON or a redirect."""
    snapshot_id = parse_positive_int64(request, "snapshot", "Snapshot was not found.")

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    try:
        page, safety = await restore_snapshot(snapshot_id, actor_id=actor_id)
    except SnapshotRestoreError as exc:
        if request.expects_json():
            return json_response({"error": str(exc)}, status=422)
        request.session.flash("pages_error", str(exc))
        return redirect(address("snapshots.index"), status=303)

    if request.expects_json():
        settings = services_of(Settings)
        canvas_html = await render_blocks(
            page.blocks or [], editing=True, registry=settings.registry, locale=page.locale
        )
        return json_response(
            {
                "id": page.id,
                "title": page.title,
                "slug": page.slug,
                "locale": page.locale,
                "description": page.description,
                "og_image": page.og_image,
                "canonical_url": page.canonical_url,
                "noindex": page.noindex,
                "is_homepage": page.is_homepage,
                "header_slug": format_chrome_ref(page.header_slug),
                "footer_slug": format_chrome_ref(page.footer_slug),
                "status": page.status,
                "is_published": page.is_published,
                "has_unpublished_changes": page.has_unpublished_changes,
                "publish_at": format_instant(page.publish_at),
                "unpublish_at": format_instant(page.unpublish_at),
                "version": page.version,
                "public_url": page_public_url(page) if page.is_published else None,
                "blocks": page.blocks or [],
                "html": str(canvas_html),
                "safety_snapshot_id": safety.id if safety is not None else None,
            }
        )

    message = _("Restored '{title}' from snapshot #{id}.", title=page.title, id=snapshot_id)
    if page.has_unpublished_changes:
        message += " " + _("It has unpublished changes: publish to show them.")
    elif not page.is_published:
        message += " " + _("It is a draft: publish to put it online.")
    request.session.flash("pages_status", message)
    return redirect(address("edit", page.id), status=303)
