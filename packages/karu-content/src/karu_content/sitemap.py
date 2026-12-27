"""The published entries and their lists, for the ``sitemap.xml`` of ``karu-pages``."""

from __future__ import annotations

from datetime import datetime

from karu import db, services_of
from karu_pages import SitemapEntry

from karu_content.models import ContentEntry
from karu_content.settings import Settings
from karu_content.urls import collection_index_url, entry_url


async def sitemap_entries() -> list[SitemapEntry]:
    """Return every published entry in each of its languages, and the lists that have any."""
    settings = services_of(Settings)
    stmt = (
        ContentEntry.published()
        .with_only_columns(
            ContentEntry.collection_slug,
            ContentEntry.slug,
            ContentEntry.locale,
            ContentEntry.updated_at,
        )
        .order_by(ContentEntry.collection_slug, ContentEntry.slug, ContentEntry.locale)
    )
    async with db.session(read_only=True) as session:
        rows = (await session.execute(stmt)).all()

    entries: list[SitemapEntry] = []
    newest: dict[str, datetime | None] = {}
    for collection, slug, locale, updated_at in rows:
        # The page of an entry is /{slug}, so a slug with "/" has no address to list.
        if settings.collection(collection) is None or "/" in slug:
            continue
        entries.append(SitemapEntry(entry_url(collection, slug, locale=locale), updated_at))
        latest = newest.get(collection)
        newest[collection] = max(filter(None, (latest, updated_at)), default=None)
    lists = [
        SitemapEntry(collection_index_url(col), newest[col.slug])
        for col in settings.collections
        if col.slug in newest
    ]
    return lists + entries
