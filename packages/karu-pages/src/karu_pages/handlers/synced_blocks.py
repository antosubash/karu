"""Reusable synced blocks resource: index, create, store, edit, update, and destroy."""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.auth import user
from karu.db import NotFoundError, UniqueViolationError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, json_response, redirect

from karu_pages.blocks import BlockValidationError, is_valid_slug, normalize_slug, validate_blocks
from karu_pages.caching import bump_cache_generation
from karu_pages.events import SyncedBlockSaved, emit
from karu_pages.models import SyncedBlock
from karu_pages.settings import Settings
from karu_pages.urls import address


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
                ]
            }
        )
    return view("pages::synced_blocks", {"paginator": paged})


async def create(request: Request) -> Response:
    """Render the form to create a reusable synced section."""
    del request
    return view(
        "pages::synced_block_form",
        {
            "item": None,
            "blocks_json": json.dumps(
                [
                    {
                        "type": "cta",
                        "props": {
                            "heading": "Stay in the loop",
                            "body": "Edit this synced section once to update every page.",
                            "button_label": "Subscribe",
                            "button_url": "#",
                            "theme": "accent",
                        },
                    }
                ],
                indent=2,
            ),
            "error": "",
        },
    )


async def store(request: Request) -> Response:
    """Validate and save a new reusable synced section."""
    form = await request.form()
    name = str(form.get("name") or "").strip()
    raw_slug = str(form.get("slug") or "").strip()
    description = str(form.get("description") or "").strip()[:500]
    raw_blocks_json = str(form.get("blocks_json") or "[]").strip()

    slug = normalize_slug(raw_slug or name)
    error = _validate_fields(name, slug)
    blocks: list[dict[str, Any]] = []
    if not error:
        blocks, error = _parse_and_validate_blocks(raw_blocks_json, self_slug=slug)

    if error:
        return view(
            "pages::synced_block_form",
            {
                "item": None,
                "old": {"name": name, "slug": raw_slug, "description": description},
                "blocks_json": raw_blocks_json,
                "error": error,
            },
            status=422,
        )

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    item = SyncedBlock(
        name=name,
        slug=slug,
        description=description,
        blocks=blocks,
        author_id=actor_id,
    )
    try:
        async with db.session() as session:
            session.add(item)
            await session.flush()
    except UniqueViolationError:
        return view(
            "pages::synced_block_form",
            {
                "item": None,
                "old": {"name": name, "slug": slug, "description": description},
                "blocks_json": raw_blocks_json,
                "error": _("Another synced section already uses this slug."),
            },
            status=422,
        )

    await bump_cache_generation()
    await emit(SyncedBlockSaved(item.id, item.slug, action="created", actor_id=actor_id))
    request.session.flash("pages_status", _("Synced section created."))
    return redirect(address("synced_blocks.index"), status=303)


async def edit(request: Request) -> Response:
    """Render the edit form for an existing synced section."""
    item = await _find_or_404(request)
    return view(
        "pages::synced_block_form",
        {
            "item": item,
            "blocks_json": json.dumps(item.blocks or [], indent=2),
            "error": "",
        },
    )


async def update(request: Request) -> Response:
    """Update a synced section and invalidate cached pages referencing it."""
    item_id = _item_id(request)
    form = await request.form()
    name = str(form.get("name") or "").strip()
    raw_slug = str(form.get("slug") or "").strip()
    description = str(form.get("description") or "").strip()[:500]
    raw_blocks_json = str(form.get("blocks_json") or "[]").strip()

    slug = normalize_slug(raw_slug or name)
    error = _validate_fields(name, slug)
    blocks: list[dict[str, Any]] = []
    if not error:
        blocks, error = _parse_and_validate_blocks(raw_blocks_json, self_slug=slug)

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None

    try:
        async with db.session() as session:
            item = await session.get(SyncedBlock, item_id)
            if item is None:
                raise NotFoundError("Synced section was not found.")
            if error:
                return view(
                    "pages::synced_block_form",
                    {
                        "item": item,
                        "old": {"name": name, "slug": raw_slug, "description": description},
                        "blocks_json": raw_blocks_json,
                        "error": error,
                    },
                    status=422,
                )
            item.name = name
            item.slug = slug
            item.description = description
            item.blocks = blocks
            await session.flush()
    except UniqueViolationError:
        async with db.session(read_only=True) as session:
            existing = await session.get(SyncedBlock, item_id)
        if existing is None:
            raise NotFoundError("Synced section was not found.") from None
        return view(
            "pages::synced_block_form",
            {
                "item": existing,
                "old": {"name": name, "slug": slug, "description": description},
                "blocks_json": raw_blocks_json,
                "error": _("Another synced section already uses this slug."),
            },
            status=422,
        )

    await bump_cache_generation()
    await emit(SyncedBlockSaved(item.id, item.slug, action="updated", actor_id=actor_id))
    request.session.flash("pages_status", _("Synced section updated across all pages."))
    return redirect(address("synced_blocks.index"), status=303)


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


def _validate_fields(name: str, slug: str) -> str:
    if not name or len(name) > 160:
        return _("Name must be between 1 and 160 characters.")
    if not is_valid_slug(slug) or "/" in slug:
        return _("Use lowercase letters, numbers, and hyphens for the synced section slug.")
    return ""


def _parse_and_validate_blocks(
    raw_json: str, *, self_slug: str
) -> tuple[list[dict[str, Any]], str]:
    try:
        parsed = json.loads(raw_json or "[]")
    except json.JSONDecodeError as exc:
        return [], f"{_('Blocks must be valid JSON.')} ({exc.msg})"
    try:
        validated = validate_blocks(parsed, services_of(Settings).registry)
    except BlockValidationError as exc:
        return [], str(exc)
    if _references_slug(validated, self_slug):
        return [], _("A synced section cannot embed itself.")
    return validated, ""


def _references_slug(blocks: list[dict[str, Any]], target: str) -> bool:
    for block in blocks:
        if block.get("type") == "synced-block":
            ref = normalize_slug(str(block.get("props", {}).get("synced_slug", "")))
            if ref == target:
                return True
        for children in (block.get("slots") or {}).values():
            if isinstance(children, list) and _references_slug(children, target):
                return True
    return False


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
