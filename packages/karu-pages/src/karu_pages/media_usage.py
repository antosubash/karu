"""Find where the builder's content shows an uploaded image."""

from __future__ import annotations

from collections.abc import Collection
from urllib.parse import urlsplit

import sqlalchemy as sa
from karu import db, require_app
from karu.i18n import gettext as _

from karu_pages.bundle_media import map_strings, references
from karu_pages.models import Page, SiteChrome, SyncedBlock


async def media_usage(ids: Collection[int]) -> dict[int, list[str]]:
    """Return the names of the pages, synced sections, headers and footers that show each image.

    Drafts and published copies both count. Content of other packages isn't searched.
    """
    used: dict[int, list[str]] = {asset_id: [] for asset_id in ids}
    if not used:
        return used

    # A social image is often typed with the whole address of this site.
    root = urlsplit(require_app("karu_pages").urls.root)
    origin = f"{root.scheme}://{root.netloc}/"

    def note(name: str, *values: object) -> None:
        paths = map_strings(list(values), lambda text: text.replace(origin, "/"))
        for asset_id in references(paths):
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
