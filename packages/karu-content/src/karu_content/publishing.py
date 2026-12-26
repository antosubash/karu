"""Publishing and unpublishing one entry, for the studio's buttons and its JSON requests."""

from __future__ import annotations

from karu import dates, db, services_of
from karu.db import NotFoundError
from karu.i18n import gettext as _

from karu_content.caching import bump_content_cache_generation
from karu_content.events import EntryPublished, EntryUnpublished, emit
from karu_content.models import ContentEntry
from karu_content.settings import Settings
from karu_content.snapshots import record_snapshot
from karu_content.urls import entry_public_url


async def publish_entry(entry_id: int, *, actor_id: str | None) -> str:
    """Publish the entry now and return its public path."""
    settings = services_of(Settings)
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
        public_url = entry_public_url(entry) or ""
        await session.flush()

    await bump_content_cache_generation()
    await emit(EntryPublished(entry_id=entry_id, collection_slug=col_slug, slug=slug, title=title))
    return public_url


async def unpublish_entry(entry_id: int, *, actor_id: str | None) -> None:
    """Return the entry to draft, cancelling any planned publication."""
    settings = services_of(Settings)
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
