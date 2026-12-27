"""Find where the builder's content shows an uploaded image."""

from __future__ import annotations

from collections.abc import Collection

import sqlalchemy as sa
from karu import db
from karu.i18n import gettext as _

from karu_pages.bundle_media import references
from karu_pages.models import Page, SiteChrome, SyncedBlock


async def media_usage(ids: Collection[int]) -> dict[int, list[str]]:
    """Return the names of the pages, synced sections, headers and footers that show each image.

    Drafts and published copies both count. Content of other packages isn't searched.
    """
    used: dict[int, list[str]] = {asset_id: [] for asset_id in ids}
    if not used:
        return used

    def note(name: str, *values: object) -> None:
        for asset_id in references(list(values)):
            if asset_id in used:
                used[asset_id].append(name)

    async with db.session(read_only=True) as session:
        pages = await session.execute(
            sa.select(
                Page.title,
                Page.slug,
                Page.og_image,
                Page.published_og_image,
                Page.blocks,
                Page.published_blocks,
            ).order_by(Page.title, Page.id)
        )
        for title, slug, *values in pages:
            note(f"{title} (/{slug})", *values)
        for model, label in (
            (SyncedBlock, _("Synced section: {name}")),
            (SiteChrome, _("Header or footer: {name}")),
        ):
            rows = await session.execute(sa.select(model.name, model.blocks).order_by(model.name))
            for name, blocks in rows:
                note(label.format(name=name), blocks)
    return used
