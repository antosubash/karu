"""Content Studio CRUD handlers for multi-collection entries."""

from __future__ import annotations

import copy
from typing import Any

import sqlalchemy as sa
from karu import dates, db, orm, services_of
from karu.auth import user
from karu.dates import to_datetime_local
from karu.db import NotFoundError, UniqueViolationError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect
from karu_pages.urls import admin_path

from karu_content.caching import bump_content_cache_generation
from karu_content.collections import Collection, validate_custom_fields
from karu_content.drafts import mark_saved, take_saved
from karu_content.entry_fields import (
    check_locale,
    check_tags,
    new_draft_key,
    read_cover_image,
    read_publish_at,
    source_of_translation,
    taken_slug,
    typed_slug,
)
from karu_content.events import EntryDeleted, EntryPublished, EntryUpdated, emit
from karu_content.languages import read_locale, translations_of, used_locales
from karu_content.markdown import estimate_reading_minutes
from karu_content.media import media_context
from karu_content.models import ContentEntry, ContentEntryTag, ContentTag
from karu_content.newsletter import create_issue_from_entry
from karu_content.publishing import publish_entry, unpublish_entry
from karu_content.redirects import public_address, remember_move
from karu_content.settings import Settings
from karu_content.snapshots import (
    create_snapshot,
    detach_entry_snapshots,
    entry_tag_names_bulk,
    record_snapshot,
)
from karu_content.sync_markdown import split_tags, sync_entry_tags
from karu_content.urls import address, entry_public_url, parse_positive_int64

_PER_PAGE = 50


def _studio_nav(request: Request, active: str) -> dict[str, Any]:
    app = request.app
    settings = services_of(Settings)
    return {
        "active_nav": active,
        "editor_id": _actor_info()[0],
        "default_locale": settings.default_locale,
        "saved_drafts": take_saved(request),
        "timezone": str(app.config.app.timezone),
        "collections": settings.collections,
        "enable_newsletter": settings.enable_newsletter,
        "admin_url": admin_path(request),
        "has_pages": app.urls.has("pages.index"),
        "pages_url": app.urls.route_path("pages.index") if app.urls.has("pages.index") else None,
        "brand": settings.brand_of(app),
    }


def _actor_info() -> tuple[str | None, str]:
    current = user()
    if current is None:
        return None, ""
    actor_id = str(current.auth_id())
    name = str(getattr(current, "name", "") or getattr(current, "email", "") or "")[:160]
    return actor_id, name


async def index(request: Request) -> Response:
    """List content entries with collection, status, and search filters."""
    settings = services_of(Settings)
    col_filter = request.query_params.get("collection", "").strip()
    status_filter = request.query_params.get("status", "").strip()
    q = request.query_params.get("q", "").strip()

    stmt = sa.select(ContentEntry)
    if col_filter and settings.collection(col_filter) is not None:
        stmt = stmt.where(ContentEntry.collection_slug == col_filter)
    else:
        col_filter = ""

    if status_filter == "published":
        stmt = stmt.where(ContentEntry.status == "published")
    elif status_filter == "scheduled":
        stmt = stmt.where(
            ContentEntry.status == "draft",
            ContentEntry.publish_at.is_not(None),
        )
    elif status_filter == "draft":
        stmt = stmt.where(ContentEntry.status == "draft", ContentEntry.publish_at.is_(None))
    else:
        status_filter = ""

    if q:
        stmt = stmt.where(
            sa.or_(
                ContentEntry.title.icontains(q, autoescape=True),
                ContentEntry.slug.icontains(q, autoescape=True),
            )
        )

    async with db.session(read_only=True) as session:
        ordered = stmt.order_by(ContentEntry.updated_at.desc(), ContentEntry.id.desc())
        page = max(1, request.query_int("page", 1))
        paged = await orm.paginate(session, ordered, page=page, per_page=_PER_PAGE)
        if page > paged.last_page:  # the last row of the last page is gone
            paged = await orm.paginate(session, ordered, page=paged.last_page, per_page=_PER_PAGE)
        counts_rows = (
            await session.execute(
                sa.select(ContentEntry.collection_slug, sa.func.count(ContentEntry.id)).group_by(
                    ContentEntry.collection_slug
                )
            )
        ).all()
    counts = {slug: int(cnt) for slug, cnt in counts_rows}
    total_count = sum(counts.values())

    rows = [
        {
            "entry": entry,
            "collection": settings.collection(entry.collection_slug),
            "public_url": entry_public_url(entry),
        }
        for entry in paged.items
    ]
    return view(
        "content::studio/entries_index",
        {
            **_studio_nav(request, "entries"),
            "rows": rows,
            "paginator": paged,
            "col_filter": col_filter,
            "status_filter": status_filter,
            "q": q,
            "counts": counts,
            "total_count": total_count,
        },
    )


async def create(request: Request) -> Response:
    """Show the new-entry creation form for a chosen collection."""
    settings = services_of(Settings)
    col_slug = request.query_params.get("collection", "").strip()
    wanted = request.query_params.get("translation_of", "")
    async with db.session(read_only=True) as session:
        tags = list((await session.scalars(sa.select(ContentTag).order_by(ContentTag.name))).all())
        source = await source_of_translation(session, wanted)
        source_tags = await entry_tag_names_bulk(session, (source.id,)) if source else {}
        locales = await used_locales(session)
    collection = settings.collection(source.collection_slug if source else col_slug)
    collection = collection or settings.collections[0]
    prefilled: dict[str, str] = {}
    tags_csv = ""
    if source is not None:
        # The translation starts as a copy, under the same address, which is what links the two.
        tags_csv = ", ".join(source_tags.get(source.id, []))
        prefilled = {
            "title": source.title,
            "slug": source.slug,
            "locale": "",
            "summary": source.summary,
            "body_format": source.body_format,
            "body_markdown": source.body_markdown,
            "cover_image": source.cover_image,
        }
    return view(
        "content::studio/entry_form",
        {
            **_studio_nav(request, "entries"),
            **await media_context(),
            "entry": None,
            "collection": collection,
            "tags": tags,
            "selected_tags": set(),
            "tags_csv": tags_csv,
            "submitted": prefilled,
            "locales": locales,
            "source": source,
            "draft_key": new_draft_key(collection, source),
            "field_values": source.fields
            if source
            else {f.name: f.default for f in collection.fields},
            "errors": {},
            "form_action": address("entries.store"),
        },
    )


async def store(request: Request) -> Response:
    """Create a new content entry (Markdown or visual Page Builder)."""
    settings = services_of(Settings)
    form = await request.form()
    col_slug = str(form.get("collection_slug") or "").strip()
    collection = settings.collection(col_slug) or settings.collections[0]
    raw_locale = str(form.get("locale") or "").strip()
    locale = read_locale(raw_locale)
    async with db.session(read_only=True) as session:
        source = await source_of_translation(session, str(form.get("translation_of") or ""))
    draft_key = new_draft_key(collection, source)
    title = str(form.get("title") or "").strip()
    raw_slug = str(form.get("slug") or "").strip() or title
    new_slug = typed_slug(raw_slug, keep=source)
    summary = str(form.get("summary") or "").strip()
    body_format = str(form.get("body_format") or collection.default_format).strip()
    if body_format not in ("markdown", "blocks"):
        body_format = collection.default_format
    body_markdown = str(form.get("body_markdown") or "")
    cover_raw = str(form.get("cover_image") or "").strip()
    publish_now = str(form.get("action") or "").strip() == "publish"
    publish_at_raw = str(form.get("publish_at") or "").strip()
    raw_tags = str(form.get("tags") or "")
    tag_names = split_tags(raw_tags)

    raw_custom = {f.name: form.get(f"field_{f.name}") for f in collection.fields}
    cleaned_fields, errors = validate_custom_fields(collection, raw_custom)
    if not title:
        errors["title"] = _("Title is required.")
    if not new_slug:
        errors["slug"] = _("A valid URL slug is required.")
    cover_image = read_cover_image(cover_raw, errors)
    publish_at = read_publish_at(publish_at_raw, errors)
    check_tags(tag_names, errors)
    check_locale(locale, errors)

    submitted = {
        "locale": raw_locale,
        "title": title,
        "slug": new_slug,
        "summary": summary,
        "body_format": body_format,
        "body_markdown": body_markdown,
        "cover_image": cover_raw,
        "tags_csv": raw_tags,
        "publish_at": publish_at_raw,
    }
    if errors:
        return await _render_form_error(
            request,
            collection=collection,
            entry=None,
            field_values=cleaned_fields,
            errors=errors,
            form_action=address("entries.store"),
            submitted=submitted,
            source=source,
        )

    actor_id, actor_name = _actor_info()
    now = dates.now()
    try:
        async with db.session() as session:
            conflict = (
                await session.scalars(
                    sa.select(ContentEntry).where(
                        ContentEntry.collection_slug == collection.slug,
                        ContentEntry.locale == locale,
                        ContentEntry.slug == new_slug,
                    )
                )
            ).first()
            if conflict is not None:
                errors["slug"] = taken_slug()
                return await _render_form_error(
                    request,
                    collection=collection,
                    entry=None,
                    field_values=cleaned_fields,
                    errors=errors,
                    form_action=address("entries.store"),
                    submitted=submitted,
                    source=source,
                )

            entry = ContentEntry(
                collection_slug=collection.slug,
                title=title[:255],
                slug=new_slug,
                locale=locale,
                summary=summary,
                body_format=body_format,
                body_markdown=body_markdown,
                # A translation of a builder page starts with its blocks, ready to be translated.
                blocks=copy.deepcopy(source.blocks) if source and body_format == "blocks" else [],
                fields=cleaned_fields,
                cover_image=cover_image,
                status="published" if publish_now else "draft",
                published_at=now if publish_now else None,
                publish_at=None if publish_now else publish_at,
                author_id=actor_id,
                author_name=actor_name,
                reading_minutes=estimate_reading_minutes(body_markdown),
            )
            session.add(entry)
            await session.flush()
            await sync_entry_tags(session, entry.id, tag_names)
            entry_id = entry.id
            await session.flush()
    except UniqueViolationError:
        errors["slug"] = taken_slug()
        return await _render_form_error(
            request,
            collection=collection,
            entry=None,
            field_values=cleaned_fields,
            errors=errors,
            form_action=address("entries.store"),
            submitted=submitted,
            source=source,
        )

    mark_saved(request, f"entry:{draft_key}")
    if publish_now:
        await bump_content_cache_generation()
        await emit(EntryPublished(entry_id, collection.slug, new_slug, title))
    if body_format == "blocks":
        return redirect(address("entries.blocks.edit", entry_id), status=303)
    request.session.flash("content_status", _("Published.") if publish_now else _("Saved."))
    return redirect(address("entries.edit", entry_id), status=303)


async def edit(request: Request) -> Response:
    """Show the studio editor for an existing entry."""
    settings = services_of(Settings)
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    async with db.session(read_only=True) as session:
        entry = await session.get(ContentEntry, entry_id)
        if entry is None:
            raise NotFoundError(_("Entry not found."))
        tags = list((await session.scalars(sa.select(ContentTag).order_by(ContentTag.name))).all())
        entry_tag_ids = set(
            (
                await session.scalars(
                    sa.select(ContentEntryTag.tag_id).where(ContentEntryTag.entry_id == entry_id)
                )
            ).all()
        )
        translations = await translations_of(session, entry)
        locales = await used_locales(session)
    collection = settings.collection(entry.collection_slug) or settings.collections[0]
    selected_names = [t.name for t in tags if t.id in entry_tag_ids]
    return view(
        "content::studio/entry_form",
        {
            **_studio_nav(request, "entries"),
            **await media_context(),
            "entry": entry,
            "collection": collection,
            "tags": tags,
            "selected_tags": set(selected_names),
            "tags_csv": ", ".join(selected_names),
            "locales": locales,
            "translations": translations,
            "field_values": entry.fields or {},
            "public_url": entry_public_url(entry, collection),
            "errors": {},
            "form_action": address("entries.update", entry.id),
        },
    )


async def update(request: Request) -> Response:
    """Save an entry, then do what the pressed button asks: publish it, send it and so on."""
    settings = services_of(Settings)
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    form = await request.form()
    action = str(form.get("action") or "save")
    if action == "unpublish":
        # First, so that a field that can't be saved never keeps an entry online.
        await unpublish_entry(entry_id, actor_id=_actor_info()[0])

    try:
        async with db.session() as session:
            entry = await session.get(ContentEntry, entry_id, with_for_update=True)
            if entry is None:
                raise NotFoundError(_("Entry not found."))
            collection = settings.collection(entry.collection_slug) or settings.collections[0]

            title = str(form.get("title") or "").strip()
            raw_slug = str(form.get("slug") or "").strip() or title
            new_slug = typed_slug(raw_slug, keep=entry)
            summary = str(form.get("summary") or "").strip()
            raw_locale = str(form.get("locale") or "").strip()
            # A language stored before it was checked doesn't stop a save.
            unchanged = raw_locale in ("", entry.locale)
            locale = entry.locale if unchanged else read_locale(raw_locale)
            body_format = str(form.get("body_format") or entry.body_format).strip()
            if body_format not in ("markdown", "blocks"):
                body_format = entry.body_format
            body_markdown = str(form.get("body_markdown") or "")
            cover_raw = str(form.get("cover_image") or "").strip()
            publish_at_raw = str(form.get("publish_at") or "").strip()
            raw_tags = str(form.get("tags") or "")
            tag_names = split_tags(raw_tags)

            raw_custom = {f.name: form.get(f"field_{f.name}") for f in collection.fields}
            cleaned_fields, errors = validate_custom_fields(collection, raw_custom)
            if not title:
                errors["title"] = _("Title is required.")
            if not new_slug:
                errors["slug"] = _("A valid URL slug is required.")
            cover_image = read_cover_image(cover_raw, errors)
            check_tags(tag_names, errors)
            check_locale(locale, errors)
            # An untouched field keeps the stored moment, with its seconds.
            planned = entry.publish_at
            if planned is not None and publish_at_raw == to_datetime_local(planned):
                publish_at = planned
            else:
                publish_at = read_publish_at(publish_at_raw, errors)

            if not errors and (new_slug, locale) != (entry.slug, entry.locale):
                conflict = (
                    await session.scalars(
                        sa.select(ContentEntry).where(
                            ContentEntry.collection_slug == entry.collection_slug,
                            ContentEntry.locale == locale,
                            ContentEntry.slug == new_slug,
                            ContentEntry.id != entry.id,
                        )
                    )
                ).first()
                if conflict is not None:
                    errors["slug"] = taken_slug()

            submitted = {
                "title": title,
                "slug": new_slug,
                "locale": raw_locale,
                "summary": summary,
                "body_format": body_format,
                "body_markdown": body_markdown,
                "cover_image": cover_raw,
                "tags_csv": raw_tags,
                "publish_at": publish_at_raw,
            }
            if errors:
                if action == "unpublish":
                    errors["notice"] = _("The entry is now a draft.")
                return await _render_form_error(
                    request,
                    collection=collection,
                    entry=entry,
                    field_values=cleaned_fields,
                    errors=errors,
                    form_action=address("entries.update", entry.id),
                    submitted=submitted,
                )

            actor_id, _actor_name = _actor_info()
            await record_snapshot(
                session,
                entry,
                reason="before_update",
                author_id=actor_id,
                max_snapshots=settings.max_snapshots_per_entry,
            )
            old_address = public_address(entry)
            entry.title = title[:255]
            entry.slug = new_slug
            entry.summary = summary
            entry.locale = locale
            entry.body_format = body_format
            entry.body_markdown = body_markdown
            entry.fields = cleaned_fields
            entry.cover_image = cover_image
            if entry.status == "draft":
                entry.publish_at = publish_at
            entry.reading_minutes = estimate_reading_minutes(body_markdown)
            await sync_entry_tags(session, entry.id, tag_names)
            await session.flush()
            await remember_move(session, entry, old_address)
            updated = EntryUpdated(entry.id, entry.collection_slug, entry.slug, entry.title)
    except UniqueViolationError:
        async with db.session(read_only=True) as session:
            entry = await session.get(ContentEntry, entry_id)
        col = settings.collection(entry.collection_slug) if entry else settings.collections[0]
        return await _render_form_error(
            request,
            collection=col or settings.collections[0],
            entry=entry,
            field_values=entry.fields if entry is not None else {},
            errors={"slug": taken_slug()},
            form_action=address("entries.update", entry_id),
            submitted={
                "title": str(form.get("title") or "").strip(),
                "slug": typed_slug(str(form.get("slug") or "").strip(), keep=entry),
                "locale": str(form.get("locale") or "").strip(),
                "summary": str(form.get("summary") or "").strip(),
                "body_format": str(form.get("body_format") or "markdown").strip(),
                "body_markdown": str(form.get("body_markdown") or ""),
                "cover_image": str(form.get("cover_image") or "").strip(),
                "tags_csv": str(form.get("tags") or ""),
                "publish_at": str(form.get("publish_at") or "").strip(),
            },
        )

    mark_saved(request, f"entry:{entry_id}")
    await bump_content_cache_generation()
    try:
        return await _after_saving(request, entry_id, action)
    finally:
        # Last, so that a listener that fails never stops what the button asked for.
        await emit(updated)


async def _after_saving(request: Request, entry_id: int, action: str) -> Response:
    actor_id, _actor_name = _actor_info()
    if action == "publish":
        await publish_entry(entry_id, actor_id=actor_id)
        request.session.flash("content_status", _("Published."))
    elif action == "unpublish":
        request.session.flash("content_status", _("Unpublished."))
    elif action == "snapshot":
        await create_snapshot(entry_id, author_id=actor_id, reason="manual")
        request.session.flash("content_status", _("Snapshot saved."))
    elif action == "newsletter" and services_of(Settings).enable_newsletter:
        async with db.session(read_only=True) as session:
            entry = await session.get_one(ContentEntry, entry_id)
        issue = await create_issue_from_entry(entry, author_id=actor_id)
        return redirect(address("issues.edit", issue.id), status=303)
    elif action == "visual":
        return redirect(address("entries.blocks.edit", entry_id), status=303)
    elif action == "preview":
        return redirect(address("entry_previews.show", entry_id), status=303)
    else:
        request.session.flash("content_status", _("Saved."))
    return redirect(address("entries.edit", entry_id), status=303)


async def destroy(request: Request) -> Response:
    """Delete a content entry after recording an automatic pre-delete safety snapshot."""
    entry_id = parse_positive_int64(request, "entry", _("Entry not found."))
    settings = services_of(Settings)
    actor_id, _actor_name = _actor_info()
    async with db.session() as session:
        entry = await session.get(ContentEntry, entry_id, with_for_update=True)
        if entry is None:
            raise NotFoundError(_("Entry not found."))
        await detach_entry_snapshots(session, entry.id)
        await record_snapshot(
            session,
            entry,
            reason="before_delete",
            note="Auto-snapshot before entry deletion",
            author_id=actor_id,
            max_snapshots=settings.max_snapshots_per_entry,
            detach_entry=True,
        )
        deleted = EntryDeleted(entry.id, entry.collection_slug, entry.slug)
        await session.delete(entry)
        await session.flush()
    await bump_content_cache_generation()
    await emit(deleted)
    request.session.flash(
        "studio_notice",
        _("Entry deleted. A backup snapshot was saved in Snapshots."),
    )
    return redirect(address("index"), status=303)


async def _render_form_error(
    request: Request,
    *,
    collection: Collection,
    entry: ContentEntry | None,
    field_values: dict[str, Any],
    errors: dict[str, str],
    form_action: str,
    submitted: dict[str, str] | None = None,
    source: ContentEntry | None = None,
) -> Response:
    async with db.session(read_only=True) as session:
        tags = list((await session.scalars(sa.select(ContentTag).order_by(ContentTag.name))).all())
        locales = await used_locales(session)
        translations = await translations_of(session, entry) if entry is not None else []
    return view(
        "content::studio/entry_form",
        {
            **_studio_nav(request, "entries"),
            **await media_context(),
            "entry": entry,
            "collection": collection,
            "tags": tags,
            "selected_tags": set(),
            "tags_csv": (submitted or {}).get("tags_csv", ""),
            "submitted": submitted or {},
            "locales": locales,
            "translations": translations,
            "source": source,
            "draft_key": new_draft_key(collection, source),
            "field_values": field_values,
            "public_url": entry_public_url(entry, collection) if entry is not None else None,
            "errors": errors,
            "form_action": form_action,
        },
        status=422,
    )
