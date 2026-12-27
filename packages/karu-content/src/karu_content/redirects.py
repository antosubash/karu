"""Old addresses of entries that were public, which lead to where the entry is now."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from karu_content.models import ContentEntry, ContentRedirect

type Address = tuple[str, str, str]
"""The collection, language and slug of an entry."""


def _address(entry: ContentEntry) -> Address:
    return entry.collection_slug, entry.locale, entry.slug


def public_address(entry: ContentEntry) -> Address | None:
    """Return the address readers have the entry at, or ``None`` while it isn't published.

    Ask before changing the entry, and give the answer to ``remember_move()``.
    """
    return _address(entry) if entry.is_published else None


async def remember_move(session: AsyncSession, entry: ContentEntry, old: Address | None) -> None:
    """Keep ``old`` pointing at ``entry``, which has been changed since.

    A row names the entry rather than its new address, so a second move needs no update of it.
    An address that an entry is published at wins over a remembered one.
    """
    if old is None or old == _address(entry):
        return
    collection_slug, locale, slug = old
    row = (
        await session.scalars(
            sa.select(ContentRedirect).where(
                ContentRedirect.collection_slug == collection_slug,
                ContentRedirect.locale == locale,
                ContentRedirect.slug == slug,
            )
        )
    ).first()
    if row is None:
        session.add(
            ContentRedirect(
                collection_slug=collection_slug, locale=locale, slug=slug, entry_id=entry.id
            )
        )
    else:
        row.entry_id = entry.id


async def moved_entry(
    session: AsyncSession, collection_slug: str, slug: str, locale: str | None
) -> ContentEntry | None:
    """Return the published entry that was at this address, in ``locale`` or, for ``None``, any."""
    stmt = (
        ContentEntry.published(collection_slug=collection_slug)
        .join(ContentRedirect, ContentRedirect.entry_id == ContentEntry.id)
        .where(ContentRedirect.collection_slug == collection_slug, ContentRedirect.slug == slug)
        .order_by(ContentRedirect.locale)
    )
    if locale is not None:
        stmt = stmt.where(ContentRedirect.locale == locale)
    return (await session.scalars(stmt)).first()
