"""Public reader handlers for collection listings and entry detail pages."""

from __future__ import annotations

import math
from collections.abc import Sequence
from email.utils import format_datetime
from typing import Any
from urllib.parse import urlencode

import sqlalchemy as sa
from karu import db, services_of
from karu.db import NotFoundError
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response
from karu_pages import render_blocks
from karu_pages.settings import Settings as PagesSettings

from karu_content.caching import (
    apply_public_cache_headers,
    cached_or_not_modified,
    compute_etag,
    matches_etag,
    not_modified_response,
    put_cached_payload,
)
from karu_content.collections import Collection
from karu_content.markdown import render_markdown
from karu_content.models import ContentEntry, ContentEntryTag, ContentTag
from karu_content.settings import Settings
from karu_content.urls import address, collection_index_url, entry_absolute_url, entry_public_url


def _collection_from_route(request: Request, collection_slug: str) -> Collection:
    settings = services_of(Settings)
    col = settings.collection(collection_slug)
    if col is None:
        raise NotFoundError(_("Collection not found."))
    return col


def _public_chrome(request: Request, collection: Collection) -> dict[str, Any]:
    settings = services_of(Settings)
    app = request.app
    return {
        "brand": settings.brand or app.brand,
        "collections": settings.collections,
        "collection": collection,
        "enable_newsletter": settings.enable_newsletter,
        "newsletter_action": (
            address("public.newsletter.subscribe") if settings.enable_newsletter else None
        ),
        "rss_url": address(f"public.{collection.slug}.rss") if collection.feeds else None,
        "atom_url": address(f"public.{collection.slug}.atom") if collection.feeds else None,
        "collection_url": collection_index_url(collection),
    }


async def _blocks_are_cacheable(
    blocks: list[dict[str, Any]],
    registry: Any,  # noqa: ANN401
    *,
    _depth: int = 0,
    _visited_synced: frozenset[str] = frozenset(),
) -> bool:
    """Return False if any block (including nested slots and synced blocks) sets ``cache=False``."""
    from karu_pages.blocks import normalize_slug
    from karu_pages.models import SyncedBlock

    if _depth > 6:
        return True
    for block in blocks:
        btype = str(block.get("type") or "")
        comp = registry.get(btype)
        if comp is not None and not comp.cache:
            return False
        if btype == "synced-block":
            raw_props = block.get("props")
            props = raw_props if isinstance(raw_props, dict) else {}
            synced_slug = normalize_slug(str(props.get("synced_slug") or ""))
            if synced_slug and synced_slug not in _visited_synced:
                async with db.session(read_only=True) as session:
                    synced = (
                        await session.scalars(
                            sa.select(SyncedBlock).where(SyncedBlock.slug == synced_slug)
                        )
                    ).first()
                if synced is not None and not await _blocks_are_cacheable(
                    synced.blocks or [],
                    registry,
                    _depth=_depth + 1,
                    _visited_synced=_visited_synced | {synced_slug},
                ):
                    return False
        raw_slots = block.get("slots")
        if isinstance(raw_slots, dict):
            for nested in raw_slots.values():
                if isinstance(nested, list) and not await _blocks_are_cacheable(
                    nested,
                    registry,
                    _depth=_depth + 1,
                    _visited_synced=_visited_synced,
                ):
                    return False
    return True


async def index(request: Request, *, collection_slug: str) -> Response:
    """Render a paginated public collection index with optional tag and search filters."""
    settings = services_of(Settings)
    collection = _collection_from_route(request, collection_slug)
    tag_slug = request.query_params.get("tag", "").strip()
    q = request.query_params.get("q", "").strip()
    try:
        page = max(1, int(request.query_params.get("page", "1") or "1"))
    except ValueError:
        page = 1

    ui_locale = (current_locale() or settings.default_locale).strip().lower()
    cache_key = None if q else f"index:{collection.slug}:{ui_locale}:{tag_slug}:{page}"
    if cache_key is not None:
        cached = await cached_or_not_modified(request, cache_key)
        if cached is not None:
            return cached

    per_page = collection.per_page or settings.per_page
    stmt = ContentEntry.published(collection_slug=collection.slug)
    active_tag: ContentTag | None = None

    async with db.session(read_only=True) as session:
        if tag_slug:
            active_tag = (
                await session.scalars(sa.select(ContentTag).where(ContentTag.slug == tag_slug))
            ).first()
            if active_tag is None:
                raise NotFoundError(_("Tag not found."))
            stmt = stmt.join(ContentEntryTag, ContentEntryTag.entry_id == ContentEntry.id).where(
                ContentEntryTag.tag_id == active_tag.id
            )
        if q:
            like = f"%{q}%"
            stmt = stmt.where(
                sa.or_(
                    ContentEntry.title.ilike(like),
                    ContentEntry.summary.ilike(like),
                    ContentEntry.body_markdown.ilike(like),
                )
            )

        total = int(
            (await session.scalar(sa.select(sa.func.count()).select_from(stmt.subquery()))) or 0
        )
        total_pages = max(1, math.ceil(total / per_page))
        page = min(page, total_pages)
        from sqlalchemy.orm import defer

        entries = list(
            (
                await session.scalars(
                    stmt.options(
                        defer(ContentEntry.body_markdown),
                        defer(ContentEntry.blocks),
                    )
                    .order_by(ContentEntry.published_at.desc(), ContentEntry.id.desc())
                    .offset((page - 1) * per_page)
                    .limit(per_page)
                )
            ).all()
        )
        tags = list(
            (
                await session.scalars(
                    sa.select(ContentTag)
                    .join(ContentEntryTag, ContentEntryTag.tag_id == ContentTag.id)
                    .join(ContentEntry, ContentEntry.id == ContentEntryTag.entry_id)
                    .where(
                        ContentEntry.collection_slug == collection.slug,
                        ContentEntry.status == "published",
                    )
                    .distinct()
                    .order_by(ContentTag.name)
                )
            ).all()
        )
        entry_ids = [e.id for e in entries]
        entry_tags_map: dict[int, list[ContentTag]] = {eid: [] for eid in entry_ids}
        if entry_ids:
            pairs = (
                await session.execute(
                    sa.select(ContentEntryTag.entry_id, ContentTag)
                    .join(ContentTag, ContentTag.id == ContentEntryTag.tag_id)
                    .where(ContentEntryTag.entry_id.in_(entry_ids))
                    .order_by(ContentTag.name)
                )
            ).all()
            for eid, tag_obj in pairs:
                entry_tags_map[eid].append(tag_obj)

    items = [
        {
            "entry": entry,
            "url": entry_public_url(entry, collection),
            "tags": entry_tags_map.get(entry.id, []),
            "card_fields": _visible_fields(collection, entry.fields or {}, card_only=True),
        }
        for entry in entries
    ]
    resp = view(
        "content::public/index",
        {
            **_public_chrome(request, collection),
            "items": items,
            "tags": tags,
            "active_tag": active_tag,
            "q": q,
            "page": page,
            "total_pages": total_pages,
            "total": total,
        },
    )
    if cache_key is not None:
        html = resp.body.decode("utf-8")
        etag = compute_etag(html)
        await put_cached_payload(
            cache_key,
            {"body": html, "etag": etag, "content_type": "text/html; charset=utf-8"},
        )
        if matches_etag(request, etag):
            return not_modified_response(etag=etag, cache_ttl=settings.cache_ttl)
        return apply_public_cache_headers(resp, etag=etag, cache_ttl=settings.cache_ttl)
    return resp


async def show(request: Request, *, collection_slug: str) -> Response:
    """Render a published entry (Page Builder blocks or Markdown) with custom fields and tags."""
    settings = services_of(Settings)
    collection = _collection_from_route(request, collection_slug)
    slug = request.path_value("slug").strip()
    requested_locale = request.query_params.get("locale", "").strip().lower()
    target_locale = requested_locale or settings.default_locale
    ui_locale = (current_locale() or settings.default_locale).strip().lower()

    cache_key = f"entry:{collection.slug}:{target_locale}:{ui_locale}:{slug}"
    cached = await cached_or_not_modified(request, cache_key)
    if cached is not None:
        return cached

    async with db.session(read_only=True) as session:
        entry = (
            await session.scalars(
                ContentEntry.published(collection_slug=collection.slug, locale=target_locale).where(
                    ContentEntry.slug == slug
                )
            )
        ).first()
        if entry is None and not requested_locale:
            entry = (
                await session.scalars(
                    ContentEntry.published(collection_slug=collection.slug).where(
                        ContentEntry.slug == slug
                    )
                )
            ).first()
        if entry is None:
            raise NotFoundError(_("Entry not found."))
        tags = list(
            (
                await session.scalars(
                    sa.select(ContentTag)
                    .join(ContentEntryTag, ContentEntryTag.tag_id == ContentTag.id)
                    .where(ContentEntryTag.entry_id == entry.id)
                    .order_by(ContentTag.name)
                )
            ).all()
        )

    cacheable = True
    if entry.is_visual:
        pages_settings = services_of(PagesSettings)
        cacheable = await _blocks_are_cacheable(entry.blocks or [], pages_settings.registry)

    resp = await _render_entry_response(request, collection, entry, tags)
    html = resp.body.decode("utf-8")
    etag = compute_etag(html)
    last_modified = (
        format_datetime(entry.updated_at, usegmt=True) if entry.updated_at is not None else None
    )
    if cacheable:
        await put_cached_payload(
            cache_key,
            {
                "body": html,
                "etag": etag,
                "last_modified": last_modified,
                "content_type": "text/html; charset=utf-8",
            },
        )
    if matches_etag(request, etag):
        return not_modified_response(
            etag=etag,
            cache_ttl=settings.cache_ttl if cacheable else 0,
            last_modified=last_modified,
        )
    return apply_public_cache_headers(
        resp,
        etag=etag,
        cache_ttl=settings.cache_ttl if cacheable else 0,
        last_modified=last_modified,
    )


async def _render_entry_response(
    request: Request,
    collection: Collection,
    entry: ContentEntry,
    tags: Sequence[ContentTag],
) -> Response:
    """Render a public ``ContentEntry`` view with ``form_action`` wired for embedded forms."""
    if entry.is_visual:
        pages_settings = services_of(PagesSettings)
        route_name = f"content.public.{collection.slug}.forms.store"

        def _entry_form_action(block_id: str) -> str:
            if not request.app.urls.has(route_name):
                return "#"
            base = request.app.urls.route_path(route_name, form_id=block_id, slug=entry.slug)
            return f"{base}?{urlencode({'locale': entry.locale})}"

        body_html = await render_blocks(
            entry.blocks or [],
            editing=False,
            registry=pages_settings.registry,
            locale=entry.locale,
            form_action=_entry_form_action,
        )
    else:
        body_html = render_markdown(entry.body_markdown)

    return view(
        "content::public/show",
        {
            **_public_chrome(request, collection),
            "entry": entry,
            "tags": tags,
            "body_html": body_html,
            "custom_fields": _visible_fields(collection, entry.fields or {}, card_only=False),
            "canonical_url": entry_absolute_url(entry, collection),
        },
    )


def _visible_fields(
    collection: Collection,
    values: dict[str, Any],
    *,
    card_only: bool,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for spec in collection.fields:
        if card_only and not spec.show_in_card:
            continue
        val = values.get(spec.name)
        if val in (None, "", False):
            continue
        display = val
        if spec.kind == "select":
            option_map = dict(spec.options)
            display = option_map.get(str(val), val)
        elif spec.kind == "checkbox":
            display = _("Yes")
        rows.append(
            {
                "name": spec.name,
                "label": spec.label,
                "kind": spec.kind,
                "value": val,
                "display": display,
            }
        )
    return rows
