"""Find where the builder's content shows an uploaded image."""

from __future__ import annotations

import json
import re
from collections.abc import Collection

import sqlalchemy as sa
from karu import db
from karu.i18n import gettext as _

from karu_pages.models import Page, SiteChrome, SyncedBlock

# Both addresses of an image: the builder's own and the public one. A setting decides which one a
# block got when the image was picked, so both count.
_MEDIA_PATH = re.compile(r"/(?:_media/(\d+)|media/(\d+)/file)")


async def media_usage(ids: Collection[int]) -> dict[int, list[str]]:
    """Return the names of the pages, synced sections, headers and footers that show each image.

    Drafts and published copies both count. Content of other packages isn't searched.
    """
    used: dict[int, list[str]] = {asset_id: [] for asset_id in ids}
    if not used:
        return used

    def note(name: str, *values: object) -> None:
        text = json.dumps(values)
        for match in _MEDIA_PATH.finditer(text):
            names = used.get(int(match[1] or match[2]))
            if names is not None and name not in names:
                names.append(name)

    async with db.session(read_only=True) as session:
        pages = await session.execute(
            sa.select(
                Page.title,
                Page.og_image,
                Page.published_og_image,
                Page.blocks,
                Page.published_blocks,
            ).order_by(Page.title, Page.id)
        )
        for title, *values in pages:
            note(title, *values)
        for model, label in (
            (SyncedBlock, _("Synced section: {name}")),
            (SiteChrome, _("Header or footer: {name}")),
        ):
            rows = await session.execute(sa.select(model.name, model.blocks).order_by(model.name))
            for name, blocks in rows:
                note(label.format(name=name), blocks)
    return used
