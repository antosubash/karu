"""Visual Page Builder handlers for inline ``entry.blocks`` powered by ``karu-pages``."""

from __future__ import annotations

from karu import db, services_of
from karu.auth import user
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, json_response
from karu_pages import BlockValidationError, validate_blocks
from karu_pages.settings import Settings as PagesSettings
from karu_pages.studio import editor_view

from karu_content.caching import bump_content_cache_generation
from karu_content.events import EntryUpdated, emit
from karu_content.models import ContentEntry
from karu_content.settings import Settings
from karu_content.snapshots import record_snapshot
from karu_content.urls import address, entry_public_url, parse_positive_int64


def _entry_record(entry: ContentEntry) -> dict[str, object]:
    pub_url = entry_public_url(entry) if entry.is_published else ""
    return {
        "id": entry.id,
        "title": entry.title,
        "slug": entry.slug,
        "locale": entry.locale,
        "description": entry.summary,
        "og_image": entry.cover_image,
        "canonical_url": "",
        "status": entry.status,
        "is_published": entry.is_published,
        "has_unpublished_changes": False,
        "public_url": pub_url or "",
    }


async def edit(request: Request) -> Response:
    """Open ``karu-pages``'s drag-and-drop Studio to edit ``entry.blocks`` inline."""
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    async with db.session(read_only=True) as session:
        entry = await session.get(ContentEntry, entry_id)
        if entry is None:
            raise NotFoundError(_("Entry not found."))

    record = _entry_record(entry)
    return await editor_view(
        kind="entry",
        record=record,
        blocks=entry.blocks or [],
        urls={
            "save": address("entries.blocks.update", entry.id),
            "publish": address("publications.store", entry.id),
            "unpublish": address("publications.destroy", entry.id),
            "snapshots": f"{address('snapshots.index')}?entry_id={entry.id}",
            "snapshots_page": address("snapshots.index"),
            "create_snapshot": address("entries.snapshots.store", entry.id),
            "public": str(record["public_url"]),
            "index": address("entries.edit", entry.id),
        },
        context={
            "page": record,
            "public_url": record["public_url"],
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
    try:
        payload = await request.json()
    except ValueError:
        return json_response({"error": _("Request body must be valid JSON.")}, status=422)
    if not isinstance(payload, dict):
        return json_response({"error": _("Request body must be a JSON object.")}, status=422)

    raw_blocks = payload.get("blocks", [])
    pages_settings = services_of(PagesSettings)
    settings = services_of(Settings)

    try:
        validated = validate_blocks(raw_blocks, registry=pages_settings.registry)
    except BlockValidationError as exc:
        return json_response(
            {"error": str(exc), "errors": getattr(exc, "errors", {})},
            status=422,
        )

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    async with db.session() as session:
        entry = await session.get(ContentEntry, entry_id, with_for_update=True)
        if entry is None:
            raise NotFoundError(_("Entry not found."))
        await record_snapshot(
            session,
            entry,
            reason="before_update",
            author_id=actor_id,
            max_snapshots=settings.max_snapshots_per_entry,
        )
        entry.body_format = "blocks"
        entry.blocks = validated
        if isinstance(payload.get("title"), str) and payload["title"].strip():
            entry.title = payload["title"].strip()[:255]
        if isinstance(payload.get("description"), str):
            entry.summary = payload["description"].strip()
        await session.flush()
        record = _entry_record(entry)
        updated = EntryUpdated(entry.id, entry.collection_slug, entry.slug, entry.title)

    await bump_content_cache_generation()
    await emit(updated)
    return json_response({"ok": True, "blocks": validated, **record})
