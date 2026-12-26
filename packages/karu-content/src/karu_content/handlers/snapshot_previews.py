"""Authenticated read-only preview of any stored content snapshot before restoring."""

from __future__ import annotations

from karu import db, services_of
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.strings import slug as slugify
from karu.view import view
from karu.web import Request, Response
from karu_pages import render_blocks
from karu_pages.renderer import recording_types
from karu_pages.settings import Settings as PagesSettings

from karu_content.handlers.public import _public_chrome, _visible_fields
from karu_content.markdown import render_markdown
from karu_content.models import ContentSnapshot
from karu_content.settings import Settings
from karu_content.site_chrome import builder_assets
from karu_content.snapshots import SNAPSHOT_REASON_LABELS
from karu_content.urls import address, parse_positive_int64


async def show(request: Request) -> Response:
    """Render a stored ``ContentSnapshot`` in preview mode before restoring."""
    snapshot_id = parse_positive_int64(request, "snapshot", _("Snapshot not found."))
    async with db.session(read_only=True) as session:
        snapshot = await session.get(ContentSnapshot, snapshot_id)
    if snapshot is None:
        raise NotFoundError(_("Snapshot not found."))

    settings = services_of(Settings)
    collection = settings.collection(snapshot.collection_slug) or settings.collections[0]
    types: set[str] = set()
    if snapshot.body_format == "blocks":
        pages_settings = services_of(PagesSettings)
        with recording_types() as types:
            body_html = await render_blocks(
                snapshot.blocks or [],
                editing=False,
                registry=pages_settings.registry,
                locale=snapshot.locale,
            )
    else:
        body_html = render_markdown(snapshot.body_markdown)

    return view(
        "content::public/show",
        {
            **_public_chrome(request, collection),
            **builder_assets(types),
            "entry": snapshot,
            "body_html": body_html,
            "tags": [{"name": t, "slug": slugify(t)} for t in (snapshot.tags or [])],
            "custom_fields": _visible_fields(collection, snapshot.fields or {}, card_only=False),
            "canonical_url": "",
            "enable_newsletter": False,
            "snapshot_preview": {
                "id": snapshot.id,
                "reason_label": _(SNAPSHOT_REASON_LABELS.get(snapshot.reason, snapshot.reason)),
                "back_url": address("snapshots.index"),
            },
        },
    )
