"""Publish and unpublish sub-resource handlers for content entries."""

from __future__ import annotations

from karu import dates, db, services_of
from karu.auth import user
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response, redirect

from karu_content.caching import bump_content_cache_generation
from karu_content.events import EntryPublished, EntryUnpublished, emit
from karu_content.models import ContentEntry
from karu_content.settings import Settings
from karu_content.snapshots import record_snapshot
from karu_content.urls import address, entry_public_url, parse_positive_int64


async def store(request: Request) -> Response:
    """Publish a draft content entry immediately."""
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    settings = services_of(Settings)
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    async with db.session() as session:
        entry = await session.get(ContentEntry, entry_id, with_for_update=True)
        if entry is None:
            raise NotFoundError(_("Entry not found."))
        await record_snapshot(
            session,
            entry,
            reason="before_publish",
            author_id=actor_id,
            max_snapshots=settings.max_snapshots_per_entry,
        )
        entry.status = "published"
        entry.published_at = entry.published_at or dates.now()
        entry.publish_at = None
        col_slug, slug, title = entry.collection_slug, entry.slug, entry.title
        pub_url = entry_public_url(entry) or ""
        await session.flush()

    await bump_content_cache_generation()
    await emit(EntryPublished(entry_id=entry_id, collection_slug=col_slug, slug=slug, title=title))
    if request.expects_json():
        return json_response(
            {
                "status": "published",
                "is_published": True,
                "has_unpublished_changes": False,
                "public_url": pub_url,
            }
        )
    return redirect(address("entries.edit", entry_id), status=303)


async def destroy(request: Request) -> Response:
    """Return a published content entry to draft."""
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    settings = services_of(Settings)
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    async with db.session() as session:
        entry = await session.get(ContentEntry, entry_id, with_for_update=True)
        if entry is None:
            raise NotFoundError(_("Entry not found."))
        await record_snapshot(
            session,
            entry,
            reason="before_unpublish",
            author_id=actor_id,
            max_snapshots=settings.max_snapshots_per_entry,
        )
        entry.status = "draft"
        entry.publish_at = None
        col_slug, slug = entry.collection_slug, entry.slug
        await session.flush()

    await bump_content_cache_generation()
    await emit(EntryUnpublished(entry_id=entry_id, collection_slug=col_slug, slug=slug))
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
