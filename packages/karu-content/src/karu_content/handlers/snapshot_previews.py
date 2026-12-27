"""Authenticated read-only preview of any stored content snapshot before restoring."""

from __future__ import annotations

from karu import db, services_of
from karu.db import NotFoundError
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response
from karu_pages import render_blocks
from karu_pages.renderer import recording_types
from karu_pages.settings import Settings as PagesSettings

from karu_content.entry_page import public_chrome, visible_fields
from karu_content.markdown import render_markdown
from karu_content.models import ContentSnapshot
from karu_content.settings import Settings
from karu_content.site_chrome import builder_assets
from karu_content.snapshots import SNAPSHOT_REASON_LABELS
from karu_content.urls import address, clean_slug, parse_positive_int64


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
            **public_chrome(request, collection),
            **builder_assets(types),
            "entry": snapshot,
            "body_html": body_html,
            "tags": [{"name": t, "slug": clean_slug(t, 100)} for t in (snapshot.tags or [])],
            "custom_fields": visible_fields(collection, snapshot.fields or {}, card_only=False),
            "canonical_url": "",
            "enable_newsletter": False,
            "preview": {
                "title": _("Snapshot preview") + f" #{snapshot.id}",
                "detail": _(SNAPSHOT_REASON_LABELS.get(snapshot.reason, snapshot.reason)),
                "back_url": address("snapshots.index"),
                "back_label": _("Back to snapshots"),
                "language": current_locale() or settings.default_locale,
            },
        },
    )
