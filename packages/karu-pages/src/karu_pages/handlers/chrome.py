"""Headers & footers (site chrome) resource: index, create, store, edit, update, and destroy."""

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
    default_block,
    is_valid_locale,
    is_valid_slug,
    normalize_locale,
    normalize_slug,
    validate_blocks,
)
from karu_pages.chrome_cache import bump_chrome_cache_generation
from karu_pages.events import ChromeSaved, emit
from karu_pages.models import SiteChrome
from karu_pages.navigation import CHROME_KINDS
from karu_pages.settings import Settings
from karu_pages.studio import editor_view
from karu_pages.urls import address, admin_path, parse_positive_int64


async def index(request: Request) -> Response:
    """List reusable headers and footers (JSON or HTML management view)."""
    settings = services_of(Settings)
    kind_filter = request.query_params.get("kind", "").strip().lower()
    if kind_filter not in CHROME_KINDS:
        kind_filter = ""
    locale_filter = request.query_params.get("locale", "").strip().lower()
    page_num = max(1, request.query_int("page", 1))

    stmt = sa.select(SiteChrome).order_by(
        SiteChrome.kind.asc(),
        SiteChrome.locale.asc(),
        SiteChrome.is_default.desc(),
        SiteChrome.name.asc(),
        SiteChrome.id.asc(),
    )
    if kind_filter:
        stmt = stmt.where(SiteChrome.kind == kind_filter)
    if locale_filter:
        stmt = stmt.where(SiteChrome.locale == locale_filter)

    async with db.session(read_only=True) as session:
        paged = await orm.paginate(session, stmt, page=page_num, per_page=settings.per_page)

    if request.expects_json():
        return json_response(
            {
                "items": [
                    {
                        "id": item.id,
                        "kind": item.kind,
                        "name": item.name,
                        "slug": item.slug,
                        "locale": item.locale,
                        "description": item.description,
                        "is_default": item.is_default,
                        "block_count": len(item.blocks or ()),
                    }
                    for item in paged.items
                ]
            }
        )
    return view(
        "pages::chrome",
        {
            "paginator": paged,
            "kind_filter": kind_filter,
            "locale_filter": locale_filter,
            "admin_path": admin_path(request),
        },
    )


async def create(request: Request) -> Response:
    """Render the form that creates a new header or footer region."""
    settings = services_of(Settings)
    requested_kind = request.query_params.get("kind", "header").strip().lower()
    kind = requested_kind if requested_kind in CHROME_KINDS else "header"
    return view(
        "pages::chrome_form",
        {
            "error": "",
            "values": {
                "kind": kind,
                "locale": settings.default_locale,
                "is_default": True,
                "starter": True,
            },
            "default_locale": settings.default_locale,
            "admin_path": admin_path(request),
        },
    )


async def store(request: Request) -> Response:
    """Create a header or footer region and open it directly in the visual Studio."""
    settings = services_of(Settings)
    form = await request.form()
    kind = str(form.get("kind") or "header").strip().lower()
    name = str(form.get("name") or "").strip()
    raw_slug = str(form.get("slug") or "").strip()
    raw_locale = str(form.get("locale") or "").strip()
    description = str(form.get("description") or "").strip()[:500]
    is_default = str(form.get("is_default") or "").lower() in ("1", "true", "on", "yes")
    use_starter = str(form.get("starter") or "").lower() in ("1", "true", "on", "yes")

    slug = normalize_slug(raw_slug or name)
    loc = normalize_locale(raw_locale, default=settings.default_locale)
    error = _validate_fields(kind, name, slug, loc)

    initial_blocks: list[dict[str, Any]] = []
    if not error and use_starter:
        starter_type = "navbar" if kind == "header" else "footer"
        comp = settings.registry.get(starter_type)
        if comp is not None:
            initial_blocks = [default_block(comp)]

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    item = SiteChrome(
        kind=kind,
        name=name,
        slug=slug,
        locale=loc,
        description=description,
        is_default=is_default,
        blocks=initial_blocks,
        author_id=actor_id,
    )
    if not error:
        try:
            async with db.session() as session:
                if is_default:
                    await session.execute(
                        sa.update(SiteChrome)
                        .where(SiteChrome.locale == loc, SiteChrome.kind == kind)
                        .values(is_default=False)
                    )
                session.add(item)
                await session.flush()
        except UniqueViolationError:
            error = _("Another header or footer already uses this slug in this locale.")

    if error:
        values = {
            "kind": kind if kind in CHROME_KINDS else "header",
            "name": name,
            "slug": raw_slug,
            "locale": raw_locale or settings.default_locale,
            "description": description,
            "is_default": is_default,
            "starter": use_starter,
        }
        return view(
            "pages::chrome_form",
            {
                "error": error,
                "values": values,
                "default_locale": settings.default_locale,
                "admin_path": admin_path(request),
            },
            status=422,
        )

    await bump_chrome_cache_generation()
    await emit(
        ChromeSaved(item.id, item.kind, item.slug, item.locale, action="created", actor_id=actor_id)
    )
    return redirect(address("chrome.edit", item.id), status=303)


async def edit(request: Request) -> Response:
    """Open an existing header or footer region in the shared visual Studio editor."""
    item = await _find_or_404(request)
    return await editor_view(
        kind=item.kind,
        record=_record(item),
        blocks=item.blocks or [],
        urls={"save": address("chrome.update", item.id)},
        context={"item": item},
    )


async def update(request: Request) -> Response:
    """Save a header or footer region from the Studio and invalidate cached chrome."""
    item_id = parse_positive_int64(request, "chrome", "Header or footer was not found.")
    settings = services_of(Settings)
    try:
        payload = await request.json()
    except Exception:
        payload = None
    if not isinstance(payload, Mapping):
        return json_response({"error": _("Request body must be a JSON object.")}, status=422)

    name = str(payload.get("title") or "").strip()
    slug = normalize_slug(str(payload.get("slug") or "") or name)
    loc = normalize_locale(
        str(payload.get("locale") or "") if payload.get("locale") is not None else None,
        default=settings.default_locale,
    )
    description = str(payload.get("description") or "").strip()[:500]
    is_default = bool(payload.get("is_default", False))

    try:
        blocks = validate_blocks(payload.get("blocks"), settings.registry)
    except BlockValidationError as exc:
        return json_response(exc.payload(), status=422)

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    try:
        async with db.session() as session:
            item = await session.get(SiteChrome, item_id, with_for_update=True)
            if item is None:
                raise NotFoundError("Header or footer was not found.")
            if payload.get("version") not in (None, _version_of(item)):
                return json_response(
                    {
                        "error": _(
                            "This header or footer was updated in another session. "
                            "Reload before saving to avoid overwriting changes."
                        )
                    },
                    status=409,
                )
            error = _validate_fields(item.kind, name, slug, loc)
            if error:
                return json_response({"error": error}, status=422)
            if is_default:
                await session.execute(
                    sa.update(SiteChrome)
                    .where(
                        SiteChrome.locale == loc,
                        SiteChrome.kind == item.kind,
                        SiteChrome.id != item.id,
                    )
                    .values(is_default=False)
                )
            item.name = name
            item.slug = slug
            item.locale = loc
            item.description = description
            item.is_default = is_default
            item.blocks = blocks
            await session.flush()
    except UniqueViolationError:
        return json_response(
            {
                "error": _("Another header or footer already uses this slug in this locale."),
                "field": "slug",
            },
            status=422,
        )

    await bump_chrome_cache_generation()
    await emit(
        ChromeSaved(item.id, item.kind, item.slug, item.locale, action="updated", actor_id=actor_id)
    )
    return json_response({**_record(item), "blocks": item.blocks or []})


async def destroy(request: Request) -> Response:
    """Delete a header or footer region and invalidate cached chrome."""
    item_id = parse_positive_int64(request, "chrome", "Header or footer was not found.")
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    async with db.session() as session:
        item = await session.get(SiteChrome, item_id)
        if item is None:
            raise NotFoundError("Header or footer was not found.")
        kind, slug, loc = item.kind, item.slug, item.locale
        await session.delete(item)
    await bump_chrome_cache_generation()
    await emit(ChromeSaved(item_id, kind, slug, loc, action="deleted", actor_id=actor_id))
    if request.expects_json():
        return json_response({"deleted": True, "id": item_id})
    request.session.flash(
        "pages_status",
        _("Header deleted.") if kind == "header" else _("Footer deleted."),
    )
    return redirect(address("chrome.index"), status=303)


def _validate_fields(kind: str, name: str, slug: str, loc: str) -> str:
    if kind not in CHROME_KINDS:
        return _("Choose either header or footer.")
    if not name or len(name) > 160:
        return _("Name must be between 1 and 160 characters.")
    if not is_valid_slug(slug) or "/" in slug:
        return _("Use lowercase letters, numbers, and hyphens for the slug.")
    if not is_valid_locale(loc):
        return _("Enter a valid locale tag like 'en' or 'es'.")
    return ""


def _record(item: SiteChrome) -> dict[str, Any]:
    return {
        "id": item.id,
        "kind": item.kind,
        "title": item.name,
        "slug": item.slug,
        "locale": item.locale,
        "description": item.description,
        "is_default": item.is_default,
        "version": _version_of(item),
    }


def _version_of(item: SiteChrome) -> str:
    body = json.dumps(
        [item.name, item.slug, item.locale, item.description, item.is_default, item.blocks or []],
        sort_keys=True,
    )
    return hashlib.sha256(body.encode()).hexdigest()[:16]


async def _find_or_404(request: Request) -> SiteChrome:
    item_id = parse_positive_int64(request, "chrome", "Header or footer was not found.")
    async with db.session(read_only=True) as session:
        item = await session.get(SiteChrome, item_id)
    if item is None:
        raise NotFoundError("Header or footer was not found.")
    return item
