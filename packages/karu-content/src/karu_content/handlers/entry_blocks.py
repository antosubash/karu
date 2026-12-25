"""Visual Page Builder handlers for inline ``entry.blocks`` powered by ``karu-pages``."""

from __future__ import annotations

from karu import db, services_of
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response
from karu_pages import BlockValidationError, validate_blocks
from karu_pages.settings import Settings as PagesSettings
from karu_pages.studio import editor_view

from karu_content.models import ContentEntry
from karu_content.urls import address, entry_public_url, parse_positive_int64


async def edit(request: Request) -> Response:
    """Open ``karu-pages``'s drag-and-drop Studio to edit ``entry.blocks`` inline."""
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    async with db.session(read_only=True) as session:
        entry = await session.get(ContentEntry, entry_id)
        if entry is None:
            raise NotFoundError(_("Entry not found."))

    record = {
        "id": entry.id,
        "title": entry.title,
        "slug": entry.slug,
        "locale": entry.locale,
        "description": entry.summary,
        "og_image": entry.cover_image,
        "canonical_url": "",
        "status": entry.status,
    }
    return await editor_view(
        kind="entry",
        record=record,
        blocks=entry.blocks or [],
        urls={
            "save": address("entries.blocks.update", entry.id),
            "publish": address("publications.store", entry.id),
            "unpublish": address("publications.destroy", entry.id),
            "public": entry_public_url(entry) or "",
            "index": address("entries.edit", entry.id),
        },
        context={
            "page": record,
            "public_url": entry_public_url(entry),
            "chrome_options": {"header": (), "footer": ()},
            "header_ref": "",
            "footer_ref": "",
            "back_url": address("entries.edit", entry.id),
            "back_label": _("Back to entry"),
        },
    )


async def update(request: Request) -> Response:
    """Validate and save inline Page Builder ``blocks`` JSON onto ``ContentEntry``."""
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    payload = await request.json()
    raw_blocks = payload.get("blocks", []) if isinstance(payload, dict) else []
    pages_settings = services_of(PagesSettings)

    try:
        validated = validate_blocks(raw_blocks, registry=pages_settings.registry)
    except BlockValidationError as exc:
        return json_response(
            {"error": str(exc), "errors": getattr(exc, "errors", {})},
            status=422,
        )

    async with db.session() as session:
        entry = await session.get(ContentEntry, entry_id)
        if entry is None:
            raise NotFoundError(_("Entry not found."))
        entry.body_format = "blocks"
        entry.blocks = validated
        if isinstance(payload, dict):
            if isinstance(payload.get("title"), str) and payload["title"].strip():
                entry.title = payload["title"].strip()[:255]
            if isinstance(payload.get("description"), str):
                entry.summary = payload["description"].strip()
        await session.flush()

    return json_response({"ok": True, "blocks": validated})
