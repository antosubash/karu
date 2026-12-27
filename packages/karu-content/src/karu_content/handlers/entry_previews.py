"""A draft as readers will see it, for the editors of the studio alone."""

from __future__ import annotations

import sqlalchemy as sa
from karu import db, services_of
from karu.db import NotFoundError
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.web import Request, Response

from karu_content.entry_page import render_entry_response
from karu_content.models import ContentEntry, ContentEntryTag, ContentTag
from karu_content.settings import Settings
from karu_content.urls import address, parse_positive_int64


async def show(request: Request) -> Response:
    """Show the saved entry on its public page, published or not."""
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    async with db.session(read_only=True) as session:
        entry = await session.get(ContentEntry, entry_id)
        if entry is None:
            raise NotFoundError(_("Entry not found."))
        tags = list(
            await session.scalars(
                sa.select(ContentTag)
                .join(ContentEntryTag, ContentEntryTag.tag_id == ContentTag.id)
                .where(ContentEntryTag.entry_id == entry.id)
                .order_by(ContentTag.name)
            )
        )
    settings = services_of(Settings)
    collection = settings.collection(entry.collection_slug)
    if collection is None:
        raise NotFoundError(_("Collection not found."))
    # The notice is for the editor, so it is in their language, not in the entry's.
    notice = {
        "title": _("Preview"),
        "detail": _("Published") if entry.is_published else _("Not published yet"),
        "back_url": address("entries.edit", entry.id),
        "back_label": _("Back to entry"),
        "language": current_locale() or settings.default_locale,
    }
    response, _types = await render_entry_response(request, collection, entry, tags, preview=notice)
    response.headers["X-Robots-Tag"] = "noindex"
    return response
