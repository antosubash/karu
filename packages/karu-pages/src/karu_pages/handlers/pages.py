"""The pages resource: index, create, store, edit, update, and destroy."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.auth import user
from karu.dates import app_timezone
from karu.db import NotFoundError, UniqueViolationError
from karu.i18n import gettext as _
from karu.validation import ValidationError
from karu.view import view
from karu.web import Request, Response, json_response, redirect
from pydantic import BaseModel, StringConstraints

from karu_pages.blocks import (
    BlockValidationError,
    filter_known_blocks,
    is_valid_locale,
    is_valid_slug,
    normalize_locale,
    normalize_slug,
    safe_url,
    validate_blocks,
)
from karu_pages.caching import bump_page_cache_generation
from karu_pages.chrome import list_chrome_options
from karu_pages.chrome_cache import bump_chrome_cache_generation
from karu_pages.events import PageDeleted, PageSaved, emit
from karu_pages.models import Page
from karu_pages.navigation import format_chrome_ref, parse_chrome_ref
from karu_pages.redirects import clear_redirect_for_slug, record_slug_redirect
from karu_pages.scheduling import format_instant, is_overdue
from karu_pages.settings import Settings
from karu_pages.snapshots import detach_page_snapshots, record_snapshot
from karu_pages.studio import editor_view
from karu_pages.urls import address, admin_path, page_public_url, parse_positive_int64


class CreatePageForm(BaseModel):
    """Input for creating a new page."""

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    slug: Annotated[str, StringConstraints(strip_whitespace=True, max_length=160)] = ""
    locale: Annotated[str, StringConstraints(strip_whitespace=True, max_length=16)] = ""
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    preset: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] = "blank"


async def index(request: Request) -> Response:
    """Show the paginated, searchable, filterable list of pages."""
    settings = services_of(Settings)
    query_text = request.query_params.get("q", "").strip()
    status_filter = request.query_params.get("status", "").strip().lower()
    locale_filter = request.query_params.get("locale", "").strip().lower()
    if status_filter not in ("draft", "published"):
        status_filter = ""
    page_num = max(1, request.query_int("page", 1))

    stmt = sa.select(Page).order_by(Page.updated_at.desc(), Page.id.desc())
    if status_filter:
        stmt = stmt.where(Page.status == status_filter)
    if locale_filter:
        stmt = stmt.where(Page.locale == locale_filter)
    if query_text:
        stmt = stmt.where(
            sa.or_(
                Page.title.icontains(query_text, autoescape=True),
                Page.slug.icontains(query_text, autoescape=True),
            )
        )

    async with db.session(read_only=True) as session:
        paged = await orm.paginate(session, stmt, page=page_num, per_page=settings.per_page)

    rows = [
        {
            "page": item,
            "block_count": len(item.blocks or ()),
            "has_unpublished_changes": item.has_unpublished_changes,
            "public_url": page_public_url(item) if item.is_published else None,
            "schedule": _schedule(item),
        }
        for item in paged.items
    ]
    return view(
        "pages::index",
        {
            "rows": rows,
            "paginator": paged,
            "query": query_text,
            "status_filter": status_filter,
            "locale_filter": locale_filter,
            # The admin panel is another package: link to it only when the app has it.
            "admin_path": admin_path(request),
        },
    )


def _clock_text(moment: datetime) -> str:
    """Write ``moment`` in ``APP_TIMEZONE``, or as stored when that zone has no such year."""
    try:
        shown = moment.astimezone(app_timezone())
    except OverflowError:
        shown = moment
    return f"{shown:%Y-%m-%d %H:%M} {shown.tzinfo}"


def _schedule(page: Page) -> list[dict[str, Any]]:
    """Return what is planned for ``page``, for the list of pages."""
    planned = ((_("Publishes"), page.publish_at), (_("Unpublishes"), page.unpublish_at))
    return [
        {
            "label": label,
            "instant": format_instant(moment),
            "text": _clock_text(moment),
            "overdue": is_overdue(moment),
        }
        for label, moment in planned
        if moment is not None
    ]


async def create(request: Request) -> Response:
    """Show the new-page creation form with all registered starter presets."""
    settings = services_of(Settings)
    return view(
        "pages::create",
        {
            "presets": settings.presets,
            "default_locale": settings.default_locale,
            "admin_path": admin_path(request),
        },
    )


async def store(request: Request) -> Response:
    """Create a new draft page and redirect straight into the drag-and-drop editor."""
    form = await request.validate(CreatePageForm)
    settings = services_of(Settings)
    slug = normalize_slug(form.slug or form.title)
    if not is_valid_slug(slug):
        raise ValidationError(
            {"slug": [_("Use letters, numbers, and hyphens for the page slug.")]},
            old_input={"title": form.title, "slug": form.slug, "description": form.description},
        )
    loc = normalize_locale(form.locale, default=settings.default_locale)
    if not is_valid_locale(loc):
        raise ValidationError(
            {"locale": [_("Enter a valid locale tag like 'en' or 'es'.")]},
            old_input={"title": form.title, "slug": slug, "description": form.description},
        )

    preset = settings.get_preset(form.preset)
    raw_preset = preset.blocks() if preset is not None else []
    filtered_preset = filter_known_blocks(raw_preset, settings.registry)
    blocks = validate_blocks(filtered_preset, settings.registry)

    current = user()
    author_id = str(current.auth_id()) if current is not None else None
    page = Page(
        title=form.title,
        slug=slug,
        locale=loc,
        description=form.description,
        status="draft",
        blocks=blocks,
        author_id=author_id,
    )
    try:
        async with db.session() as session:
            session.add(page)
            await session.flush()
            await clear_redirect_for_slug(session, locale=loc, slug=slug)
    except UniqueViolationError as exc:
        raise ValidationError(
            {"slug": [_("Another page already uses this slug.")]},
            old_input={"title": form.title, "slug": slug, "description": form.description},
        ) from exc

    await bump_page_cache_generation()
    await emit(
        PageSaved(
            page_id=page.id,
            slug=page.slug,
            locale=page.locale,
            status=page.status,
            version=page.version,
            actor_id=author_id,
        )
    )
    request.session.flash("pages_status", _("Page created. Drag components to build it."))
    return redirect(address("edit", page.id), status=303)


async def edit(request: Request) -> Response:
    """Render the visual drag-and-drop page builder studio for one page."""
    page = await _find_or_404(request)
    pub_url = page_public_url(page) if page.is_published else None
    chrome_options = await list_chrome_options(page.locale)
    record = {
        "id": page.id,
        "title": page.title,
        "slug": page.slug,
        "locale": page.locale,
        "description": page.description,
        "og_image": page.og_image,
        "canonical_url": page.canonical_url,
        "noindex": page.noindex,
        "is_homepage": page.is_homepage,
        "header_slug": format_chrome_ref(page.header_slug),
        "footer_slug": format_chrome_ref(page.footer_slug),
        "status": page.status,
        "is_published": page.is_published,
        "has_unpublished_changes": page.has_unpublished_changes,
        "publish_at": format_instant(page.publish_at),
        "unpublish_at": format_instant(page.unpublish_at),
        "version": page.version,
        "public_url": pub_url,
    }
    return await editor_view(
        kind="page",
        record=record,
        blocks=page.blocks or [],
        urls={
            "save": address("update", page.id),
            "publish": address("publications.store", page.id),
            "unpublish": address("publications.destroy", page.id),
            "preview": address("previews.show", page.id),
            "delete": address("destroy", page.id),
            "export": address("exports.show", page.id),
            "snapshots": f"{address('snapshots.index')}?page_id={page.id}",
            "snapshots_page": address("snapshots.index"),
            "create_snapshot": address("snapshots.store", page.id),
            "share_preview": address("share_links.store", page.id),
        },
        context={
            "page": page,
            "public_url": pub_url,
            "chrome_options": chrome_options,
            "header_ref": format_chrome_ref(page.header_slug),
            "footer_ref": format_chrome_ref(page.footer_slug),
        },
    )


async def update(request: Request) -> Response:
    """Validate and save metadata and blocks (with optimistic locking and staged drafts)."""
    page_id = _page_id(request)
    payload = await _read_json_mapping(request)
    if payload is None:
        return json_response({"error": _("Request body must be a JSON object.")}, status=422)

    settings = services_of(Settings)
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    old_slug = ""
    old_locale = ""
    nav_routing_changed = False

    try:
        async with db.session() as session:
            page = await session.scalar(sa.select(Page).where(Page.id == page_id).with_for_update())
            if page is None:
                raise NotFoundError("Page was not found.")
            old_slug, old_locale, old_homepage = page.slug, page.locale, page.is_homepage

            if "version" in payload and payload["version"] is not None:
                raw_ver = payload["version"]
                if not isinstance(raw_ver, int) or isinstance(raw_ver, bool):
                    return json_response({"error": _("Invalid page version.")}, status=422)
                if raw_ver != page.version:
                    return json_response(
                        {
                            "error": _(
                                "This page was updated in another session. "
                                "Reload before saving to avoid overwriting changes."
                            ),
                            "version": page.version,
                        },
                        status=409,
                    )

            parsed, err = _parse_update_fields(page, payload, settings)
            if err is not None:
                return json_response(err, status=422)

            changed = any(getattr(page, field) != val for field, val in parsed.items())
            if changed:
                await record_snapshot(
                    session,
                    page,
                    reason="before_update",
                    author_id=actor_id,
                    max_snapshots=settings.max_snapshots_per_page,
                )
                # Preserve live published version when editing an already-published page.
                if page.is_published and page.published_blocks is None:
                    page.published_title = page.title
                    page.published_description = page.description
                    page.published_og_image = page.og_image
                    page.published_blocks = copy.deepcopy(page.blocks or [])

                next_slug = parsed["slug"]
                next_locale = parsed["locale"]
                if page.is_published and next_slug != page.slug and next_locale == page.locale:
                    await record_slug_redirect(
                        session,
                        locale=page.locale,
                        old_slug=page.slug,
                        new_slug=next_slug,
                    )
                cleared_other_homepage = bool(
                    parsed["is_homepage"] and (not page.is_homepage or next_locale != page.locale)
                )
                if cleared_other_homepage:
                    await session.execute(
                        sa.update(Page)
                        .where(Page.locale == next_locale, Page.id != page.id)
                        .values(is_homepage=False)
                    )

                for field, val in parsed.items():
                    setattr(page, field, val)
                page.version = (page.version or 1) + 1
                await clear_redirect_for_slug(session, locale=page.locale, slug=page.slug)
                nav_routing_changed = cleared_other_homepage or (
                    page.is_published
                    and (
                        page.slug != old_slug
                        or page.locale != old_locale
                        or page.is_homepage != old_homepage
                    )
                )

            await session.flush()
    except UniqueViolationError:
        return json_response(
            {"error": _("Another page already uses this slug."), "field": "slug"},
            status=422,
        )

    await bump_page_cache_generation()
    if nav_routing_changed:
        await bump_chrome_cache_generation()
    await emit(
        PageSaved(
            page_id=page.id,
            slug=page.slug,
            locale=page.locale,
            status=page.status,
            version=page.version,
            actor_id=actor_id,
        )
    )
    pub_url = page_public_url(page) if page.is_published else None
    return json_response(
        {
            "id": page.id,
            "title": page.title,
            "slug": page.slug,
            "locale": page.locale,
            "description": page.description,
            "og_image": page.og_image,
            "canonical_url": page.canonical_url,
            "noindex": page.noindex,
            "is_homepage": page.is_homepage,
            "header_slug": format_chrome_ref(page.header_slug),
            "footer_slug": format_chrome_ref(page.footer_slug),
            "status": page.status,
            "is_published": page.is_published,
            "has_unpublished_changes": page.has_unpublished_changes,
            "publish_at": format_instant(page.publish_at),
            "unpublish_at": format_instant(page.unpublish_at),
            "version": page.version,
            "public_url": pub_url,
            "blocks": page.blocks or [],
            "updated_at": page.updated_at.isoformat() if page.updated_at else None,
        }
    )


async def destroy(request: Request) -> Response:
    """Delete a page after recording an automatic pre-delete safety snapshot."""
    page_id = _page_id(request)
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    settings = services_of(Settings)
    was_published = False
    async with db.session() as session:
        page = await session.get(Page, page_id)
        if page is None:
            raise NotFoundError("Page was not found.")
        deleted_slug, deleted_locale, was_published = page.slug, page.locale, page.is_published
        await detach_page_snapshots(session, page.id)
        await record_snapshot(
            session,
            page,
            reason="before_delete",
            note="Auto-snapshot before page deletion",
            author_id=actor_id,
            max_snapshots=settings.max_snapshots_per_page,
            detach_page=True,
        )
        await session.delete(page)

    await bump_page_cache_generation()
    if was_published:
        await bump_chrome_cache_generation()
    await emit(PageDeleted(page_id, deleted_slug, deleted_locale, actor_id=actor_id))

    if request.expects_json():
        return json_response({"deleted": True, "id": page_id})
    request.session.flash(
        "pages_status",
        _("Page deleted. A backup snapshot was saved in Snapshots."),
    )
    return redirect(address("index"), status=303)


def _parse_update_fields(
    page: Page,
    payload: Mapping[str, Any],
    settings: Settings,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    result: dict[str, Any] = {
        "title": page.title,
        "slug": page.slug,
        "locale": page.locale,
        "description": page.description,
        "og_image": page.og_image,
        "canonical_url": page.canonical_url,
        "noindex": page.noindex,
        "is_homepage": page.is_homepage,
        "header_slug": page.header_slug,
        "footer_slug": page.footer_slug,
        "publish_at": page.publish_at,
        "unpublish_at": page.unpublish_at,
        "blocks": page.blocks or [],
    }
    if "title" in payload:
        raw = payload["title"]
        if not isinstance(raw, str) or not (1 <= len(raw.strip()) <= 255):
            return {}, {
                "error": _("Title must be between 1 and 255 characters."),
                "field": "title",
            }
        result["title"] = raw.strip()

    if "slug" in payload:
        raw = payload["slug"]
        if not isinstance(raw, str):
            return {}, {
                "error": _("Use letters, numbers, and hyphens for the slug."),
                "field": "slug",
            }
        slug = normalize_slug(raw)
        if not is_valid_slug(slug):
            return {}, {
                "error": _("Use letters, numbers, and hyphens for the slug."),
                "field": "slug",
            }
        result["slug"] = slug

    if "locale" in payload:
        raw = payload["locale"]
        if not isinstance(raw, str):
            return {}, {
                "error": _("Enter a valid locale tag like 'en' or 'es'."),
                "field": "locale",
            }
        loc = normalize_locale(raw, default=settings.default_locale)
        if not is_valid_locale(loc):
            return {}, {
                "error": _("Enter a valid locale tag like 'en' or 'es'."),
                "field": "locale",
            }
        result["locale"] = loc

    if "description" in payload:
        raw = payload["description"]
        desc = "" if raw is None else (raw.strip() if isinstance(raw, str) else None)
        if desc is None or len(desc) > 500:
            return {}, {
                "error": _("Description cannot exceed 500 characters."),
                "field": "description",
            }
        result["description"] = desc

    for url_field in ("og_image", "canonical_url"):
        if url_field in payload:
            raw = payload[url_field]
            val = "" if raw is None else (raw.strip() if isinstance(raw, str) else None)
            checked = safe_url(val) if val is not None else None
            if checked is None or len(checked) > 500:
                return {}, {
                    "error": _("Enter a valid http(s) or relative URL."),
                    "field": url_field,
                }
            result[url_field] = checked

    if "noindex" in payload:
        result["noindex"] = bool(payload["noindex"])
    if "is_homepage" in payload:
        result["is_homepage"] = bool(payload["is_homepage"])

    for chrome_field in ("header_slug", "footer_slug"):
        if chrome_field in payload:
            try:
                result[chrome_field] = parse_chrome_ref(payload[chrome_field])
            except ValueError:
                return {}, {
                    "error": _("Use letters, numbers, and hyphens for the slug."),
                    "field": chrome_field,
                }

    for dt_field in ("publish_at", "unpublish_at"):
        if dt_field in payload:
            dt_val, dt_err = _parse_optional_dt(payload[dt_field])
            if dt_err:
                return {}, {"error": dt_err, "field": dt_field}
            stored = format_instant(getattr(page, dt_field))
            if dt_val is not None and format_instant(dt_val) != stored and is_overdue(dt_val):
                return {}, {
                    "error": _("That time has passed. Choose a later one."),
                    "field": dt_field,
                }
            result[dt_field] = dt_val

    if "blocks" in payload:
        try:
            result["blocks"] = validate_blocks(payload["blocks"], settings.registry)
        except BlockValidationError as exc:
            return {}, {**exc.payload(), "field": exc.field}

    return result, None


def _parse_optional_dt(raw: Any) -> tuple[datetime | None, str | None]:  # noqa: ANN401
    if raw is None or raw == "":
        return None, None
    if not isinstance(raw, str):
        return None, _("Invalid schedule date/time.")
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None, _("Invalid schedule date/time.")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed, None


def _page_id(request: Request) -> int:
    return parse_positive_int64(request, "page", "Page was not found.")


async def _find_or_404(request: Request) -> Page:
    page_id = _page_id(request)
    async with db.session(read_only=True) as session:
        page = await session.get(Page, page_id)
    if page is None:
        raise NotFoundError("Page was not found.")
    return page


async def _read_json_mapping(request: Request) -> Mapping[str, Any] | None:
    try:
        data = await request.json()
    except Exception:
        return None
    return data if isinstance(data, Mapping) else None
