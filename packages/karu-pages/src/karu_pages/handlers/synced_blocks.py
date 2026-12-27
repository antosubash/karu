"""Reusable synced blocks resource: index, create, store, edit, update, and destroy."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.auth import user
from karu.db import NotFoundError, UniqueViolationError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, json_response, redirect

from karu_pages.blocks import (
    BlockValidationError,
    is_valid_slug,
    normalize_slug,
    references_section,
    validate_blocks,
)
from karu_pages.caching import bump_cache_generation
from karu_pages.chrome import REGIONS, SITE_HEADER
from karu_pages.events import SyncedBlockSaved, emit
from karu_pages.models import SyncedBlock
from karu_pages.settings import Settings
from karu_pages.studio import editor_view
from karu_pages.urls import address, admin_path


async def index(request: Request) -> Response:
    """List reusable synced sections (JSON for Studio picker or HTML management view)."""
    settings = services_of(Settings)
    page_num = max(1, request.query_int("page", 1))
    stmt = sa.select(SyncedBlock).order_by(SyncedBlock.name.asc(), SyncedBlock.id.asc())
    async with db.session(read_only=True) as session:
        paged = await orm.paginate(session, stmt, page=page_num, per_page=settings.per_page)

    if request.expects_json():
        return json_response(
            {
                "items": [
                    {
                        "id": item.id,
                        "name": item.name,
                        "slug": item.slug,
                        "description": item.description,
                        "block_count": len(item.blocks or ()),
                    }
                    for item in paged.items
                ],
                "last_page": paged.last_page,
            }
        )
    async with db.session(read_only=True) as session:
        stmt = sa.select(SyncedBlock.slug).where(SyncedBlock.slug.in_(REGIONS))
        present = set((await session.scalars(stmt)).all())
    missing = [region for region in REGIONS if region not in present]
    return view(
        "pages::synced_blocks",
        {"paginator": paged, "missing_regions": missing, "admin_path": admin_path(request)},
    )


async def create(request: Request) -> Response:
    """Render the form that names a new synced section."""
    return view(
        "pages::synced_block_form",
        {
            "error": "",
            "values": {"name": "", "slug": "", "description": ""},
            "admin_path": admin_path(request),
        },
    )


async def store(request: Request) -> Response:
    """Create an empty synced section and open it in the visual editor."""
    form = await request.form()
    name = str(form.get("name") or "").strip()
    raw_slug = str(form.get("slug") or "").strip()
    description = str(form.get("description") or "").strip()[:500]
    slug = normalize_slug(raw_slug or name)

    error = _validate_fields(name, slug)
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    blocks = _starting_blocks(slug)
    item = SyncedBlock(
        name=name, slug=slug, description=description, blocks=blocks, author_id=actor_id
    )
    if not error:
        try:
            async with db.session() as session:
                session.add(item)
                await session.flush()
        except UniqueViolationError:
            error = _("Another synced section already uses this slug.")

    if error:
        values = {"name": name, "slug": raw_slug, "description": description}
        return view(
            "pages::synced_block_form",
            {"error": error, "values": values, "admin_path": admin_path(request)},
            status=422,
        )

    await bump_cache_generation()
    await emit(SyncedBlockSaved(item.id, item.slug, action="created", actor_id=actor_id))
    return redirect(address("synced_blocks.edit", item.id), status=303)


async def edit(request: Request) -> Response:
    """Open an existing synced section in the visual editor."""
    item = await _find_or_404(request)
    return await editor_view(
        kind="synced",
        record=_record(item),
        blocks=item.blocks or [],
        urls={"save": address("synced_blocks.update", item.id)},
        context={"item": item},
    )


async def update(request: Request) -> Response:
    """Save a synced section and invalidate cached pages referencing it."""
    item_id = _item_id(request)
    try:
        payload = await request.json()
    except Exception:
        payload = None
    if not isinstance(payload, Mapping):
        return json_response({"error": _("Request body must be a JSON object.")}, status=422)

    name = str(payload.get("title") or "").strip()
    slug = normalize_slug(str(payload.get("slug") or "") or name)
    description = str(payload.get("description") or "").strip()[:500]
    error = _validate_fields(name, slug)
    if error:
        return json_response({"error": error}, status=422)
    registry = services_of(Settings).registry
    try:
        blocks = validate_blocks(payload.get("blocks"), registry)
    except BlockValidationError as exc:
        return json_response(exc.payload(), status=422)
    if references_section(blocks, slug):
        return json_response({"error": _("A synced section cannot embed itself.")}, status=422)

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    try:
        async with db.session() as session:
            item = await session.get(SyncedBlock, item_id, with_for_update=True)
            if item is None:
                raise NotFoundError("Synced section was not found.")
            if payload.get("version") not in (None, _revision(item)):
                return json_response(
                    {
                        "error": _(
                            "This synced section was updated in another session. "
                            "Reload before saving to avoid overwriting changes."
                        )
                    },
                    status=409,
                )
            item.name = name
            item.slug = slug
            item.description = description
            item.blocks = blocks
            await session.flush()
    except UniqueViolationError:
        return json_response(
            {"error": _("Another synced section already uses this slug.")}, status=422
        )

    await bump_cache_generation()
    await emit(SyncedBlockSaved(item.id, item.slug, action="updated", actor_id=actor_id))
    return json_response(_record(item) | {"blocks": item.blocks or []})


def _record(item: SyncedBlock) -> dict[str, Any]:
    return {
        "id": item.id,
        "title": item.name,
        "slug": item.slug,
        "description": item.description,
        "version": _revision(item),
    }


def _revision(item: SyncedBlock) -> str:
    """Identify what is stored, so that one editor can't silently overwrite another."""
    stored = json.dumps([item.name, item.slug, item.description, item.blocks], sort_keys=True)
    return hashlib.sha256(stored.encode()).hexdigest()[:16]


async def destroy(request: Request) -> Response:
    """Delete a reusable synced section and invalidate page cache."""
    item_id = _item_id(request)
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    async with db.session() as session:
        item = await session.get(SyncedBlock, item_id)
        if item is None:
            raise NotFoundError("Synced section was not found.")
        slug = item.slug
        await session.delete(item)
    await bump_cache_generation()
    await emit(SyncedBlockSaved(item_id, slug, action="deleted", actor_id=actor_id))
    request.session.flash("pages_status", _("Synced section deleted."))
    return redirect(address("synced_blocks.index"), status=303)


def _starting_blocks(slug: str) -> list[dict[str, Any]]:
    """Give a new site header a menu to start from."""
    settings = services_of(Settings)
    component = settings.registry.get("site-menu")
    if slug != SITE_HEADER or component is None or component.template != "pages::blocks/menu":
        return []
    # "/" is only a page here when the homepage is mounted.
    props = {} if settings.mount_homepage else {"items": []}
    return validate_blocks([{"type": "site-menu", "props": props}], settings.registry)


def _validate_fields(name: str, slug: str) -> str:
    if not name or len(name) > 160:
        return _("Name must be between 1 and 160 characters.")
    if not is_valid_slug(slug) or "/" in slug:
        return _("Use letters, numbers, and hyphens for the synced section slug.")
    return ""


def _item_id(request: Request) -> int:
    try:
        val = request.path_int("synced_block")
    except ValueError as exc:
        raise NotFoundError("Synced section was not found.") from exc
    if val < 1 or val > (1 << 63) - 1:
        raise NotFoundError("Synced section was not found.")
    return val


async def _find_or_404(request: Request) -> SyncedBlock:
    item_id = _item_id(request)
    async with db.session(read_only=True) as session:
        item = await session.get(SyncedBlock, item_id)
    if item is None:
        raise NotFoundError("Synced section was not found.")
    return item
