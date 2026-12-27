"""Public reader handlers for collection listings and entry detail pages."""

from __future__ import annotations

import math
from collections.abc import Set
from email.utils import format_datetime
from urllib.parse import urlencode

import sqlalchemy as sa
from karu import db, services_of
from karu.db import NotFoundError
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect
from karu_pages.settings import Settings as PagesSettings

from karu_content.caching import (
    apply_public_cache_headers,
    cached_or_not_modified,
    compute_etag,
    current_generation,
    matches_etag,
    not_modified_response,
    put_cached_payload,
)
from karu_content.collections import Collection
from karu_content.entry_page import public_chrome, render_entry_response, visible_fields
from karu_content.languages import asked_locale, listing_locale
from karu_content.models import ContentEntry, ContentEntryTag, ContentTag
from karu_content.page_head import language_name, list_head
from karu_content.redirects import moved_entry
from karu_content.settings import Settings
from karu_content.site_chrome import builder_assets, forms_of, site_chrome
from karu_content.urls import (
    absolute_url,
    entry_public_url,
    lookup_slug,
)

_MAX_SEARCH_LEN = 200


def _collection_from_route(request: Request, collection_slug: str) -> Collection:
    settings = services_of(Settings)
    col = settings.collection(collection_slug)
    if col is None:
        raise NotFoundError(_("Collection not found."))
    return col


async def index(request: Request, *, collection_slug: str, fresh: bool = False) -> Response:
    """Render a paginated public collection index with optional tag and search filters."""
    settings = services_of(Settings)
    collection = _collection_from_route(request, collection_slug)
    tag_slug = lookup_slug(request.query_params.get("tag", ""))
    # No database column holds a NUL, and SQLite refuses very long patterns.
    q = request.query_params.get("q", "").replace("\x00", "").strip()[:_MAX_SEARCH_LEN]
    try:
        page = max(1, int(request.query_params.get("page", "1") or "1"))
    except ValueError:
        page = 1
    requested_page = page

    ui_locale = (current_locale() or settings.default_locale).strip().lower()
    # ``fresh`` is a page shown again with what a visitor typed, which is theirs alone.
    asked = asked_locale(request)
    cache_key = None if q or fresh else f"index:{collection.slug}:{ui_locale}:{tag_slug}:{page}"
    if cache_key is not None and asked:
        cache_key = f"{cache_key}:{asked}"
    if cache_key is not None:
        cached = await cached_or_not_modified(request, cache_key)
        if cached is not None:
            return cached

    generation = await current_generation()
    per_page = collection.per_page or settings.per_page
    stmt = ContentEntry.published(collection_slug=collection.slug)
    active_tag: ContentTag | None = None

    async with db.session(read_only=True) as session:
        language = asked or await listing_locale(session, collection.slug, ui_locale)
        if language is not None:
            stmt = stmt.where(ContentEntry.locale == language)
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
            stmt = stmt.where(
                sa.or_(
                    ContentEntry.title.icontains(q, autoescape=True),
                    ContentEntry.summary.icontains(q, autoescape=True),
                    ContentEntry.body_markdown.icontains(q, autoescape=True),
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
        written_in = list(
            await session.scalars(
                ContentEntry.published(collection_slug=collection.slug)
                .with_only_columns(ContentEntry.locale)
                .distinct()
                .order_by(ContentEntry.locale)
            )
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
                        sa.true() if language is None else ContentEntry.locale == language,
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
            "card_fields": visible_fields(collection, entry.fields or {}, card_only=True),
        }
        for entry in entries
    ]
    chrome, types = await site_chrome(
        request, locale=ui_locale, form_action=forms_of(collection, lang=ui_locale, locale=asked)
    )
    cacheable = _cacheable(types)
    base = absolute_url(f"public.{collection.slug}.index")
    languages = [
        (code, f"{base}?{urlencode({'locale': code})}", language_name(code))
        for code in written_in
        if len(written_in) > 1
    ]
    kept = {"locale": asked, "tag": tag_slug, "page": page if page > 1 else ""}
    query = urlencode({name: value for name, value in kept.items() if value})
    title = _(collection.label) + (f": #{active_tag.name}" if active_tag else "")
    page_head = list_head(
        title,
        description=_(collection.description) if collection.description else "",
        # A search is not a page of its own.
        url="" if q else f"{base}?{query}" if query else base,
        site=settings.site_name(request.app),
        # Only the first pages of the whole list are translations of each other.
        languages=() if tag_slug or q or page > 1 else languages,
    )
    resp = view(
        "content::public/index",
        {
            **public_chrome(request, collection, language or ""),
            "asked_locale": asked,
            "list_locale": asked,
            "languages": languages,
            "current_language": language,
            "page_head": page_head,
            **chrome,
            **builder_assets(types),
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
        ttl = settings.cache_ttl if cacheable else 0
        # No copy of a page past the last one, which shows that one, or of the empty list of a
        # made-up language: any can be asked for.
        if cacheable and page == requested_page and (total or not asked):
            await put_cached_payload(
                cache_key,
                {"body": html, "etag": etag, "content_type": "text/html; charset=utf-8"},
                generation=generation,
            )
        if matches_etag(request, etag):
            return not_modified_response(etag=etag, cache_ttl=ttl)
        return apply_public_cache_headers(resp, etag=etag, cache_ttl=ttl)
    return resp


async def show(request: Request, *, collection_slug: str) -> Response:
    """Render a published entry (Page Builder blocks or Markdown) with custom fields and tags."""
    settings = services_of(Settings)
    collection = _collection_from_route(request, collection_slug)
    slug = lookup_slug(request.path_value("slug"))
    requested_locale = request.query_params.get("locale", "").strip().lower()
    target_locale = requested_locale or settings.default_locale
    cache_key = f"entry:{collection.slug}:{target_locale}:{slug}"
    cached = await cached_or_not_modified(request, cache_key)
    if cached is not None:
        return cached

    generation = await current_generation()
    async with db.session(read_only=True) as session:
        # An address without ?locale= means the default language, at it or moved from it,
        # before the same address in any other.
        entry: ContentEntry | None = None
        moved: ContentEntry | None = None
        for locale in (target_locale,) if requested_locale else (target_locale, None):
            stmt = ContentEntry.published(collection_slug=collection.slug, locale=locale)
            entry = (
                await session.scalars(
                    stmt.where(ContentEntry.slug == slug).order_by(ContentEntry.locale)
                )
            ).first()
            if entry is None:
                moved = await moved_entry(session, collection.slug, slug, locale)
            if entry is not None or moved is not None:
                break
        if moved is not None:
            # Not kept by browsers: the entry may move back to this address.
            url = entry_public_url(moved, collection) or ""
            return redirect(url, status=301).with_header("cache-control", "no-cache")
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

    resp, types = await render_entry_response(request, collection, entry, tags)
    cacheable = _cacheable(types)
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
            generation=generation,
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


def _cacheable(types: Set[str]) -> bool:
    registry = services_of(PagesSettings).registry
    return all(registry.cacheable(name) for name in types)
