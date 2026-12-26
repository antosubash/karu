"""Navigation menus resource: index, create, store, edit, update, and destroy."""

from __future__ import annotations

from collections.abc import Mapping

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.auth import user
from karu.db import NotFoundError, UniqueViolationError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, json_response, redirect

from karu_pages.blocks import is_valid_locale, is_valid_slug, normalize_locale, normalize_slug
from karu_pages.chrome_cache import bump_chrome_cache_generation
from karu_pages.events import MenuSaved, emit
from karu_pages.models import Page, PageMenu
from karu_pages.mounts import safe_json
from karu_pages.navigation import MenuValidationError, validate_menu_items
from karu_pages.settings import Settings
from karu_pages.urls import address, admin_path, parse_positive_int64


async def index(request: Request) -> Response:
    """List reusable navigation menus (JSON for Studio autocomplete or HTML list view)."""
    settings = services_of(Settings)
    locale_filter = request.query_params.get("locale", "").strip().lower()
    page_num = max(1, request.query_int("page", 1))
    stmt = sa.select(PageMenu).order_by(
        PageMenu.locale.asc(), PageMenu.name.asc(), PageMenu.id.asc()
    )
    if locale_filter:
        stmt = stmt.where(PageMenu.locale == locale_filter)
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
                        "locale": item.locale,
                        "description": item.description,
                        "item_count": len(item.items or ()),
                    }
                    for item in paged.items
                ],
                "last_page": paged.last_page,
            }
        )
    return view(
        "pages::menus",
        {
            "paginator": paged,
            "locale_filter": locale_filter,
            "admin_path": admin_path(request),
        },
    )


async def create(request: Request) -> Response:
    """Render the form that creates a new navigation menu."""
    settings = services_of(Settings)
    return view(
        "pages::menu_form",
        {
            "error": "",
            "values": {"locale": settings.default_locale},
            "default_locale": settings.default_locale,
            "admin_path": admin_path(request),
        },
    )


async def store(request: Request) -> Response:
    """Create a new navigation menu and redirect into the visual menu editor."""
    settings = services_of(Settings)
    form = await request.form()
    name = str(form.get("name") or "").strip()
    raw_slug = str(form.get("slug") or "").strip()
    raw_locale = str(form.get("locale") or "").strip()
    description = str(form.get("description") or "").strip()[:500]
    slug = normalize_slug(raw_slug or name)
    loc = normalize_locale(raw_locale, default=settings.default_locale)

    error = _validate_meta(name, slug, loc)
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    item = PageMenu(
        name=name,
        slug=slug,
        locale=loc,
        description=description,
        items=[],
        author_id=actor_id,
    )
    if not error:
        try:
            async with db.session() as session:
                session.add(item)
                await session.flush()
        except UniqueViolationError:
            error = _("Another menu already uses this slug in this locale.")

    if error:
        values = {
            "name": name,
            "slug": raw_slug,
            "locale": raw_locale or settings.default_locale,
            "description": description,
        }
        return view(
            "pages::menu_form",
            {
                "error": error,
                "values": values,
                "default_locale": settings.default_locale,
                "admin_path": admin_path(request),
            },
            status=422,
        )

    await bump_chrome_cache_generation()
    await emit(MenuSaved(item.id, item.slug, item.locale, action="created", actor_id=actor_id))
    return redirect(address("menus.edit", item.id), status=303)


async def edit(request: Request) -> Response:
    """Open an existing navigation menu in the structured menu editor."""
    item = await _find_or_404(request)
    async with db.session(read_only=True) as session:
        pages_rows = list(
            (
                await session.scalars(
                    sa.select(Page)
                    .order_by(Page.locale.asc(), Page.title.asc(), Page.id.asc())
                    .limit(500)
                )
            ).all()
        )
    available_pages = [
        {
            "slug": p.slug,
            "title": p.title,
            "locale": p.locale,
            "status": p.status,
            "is_homepage": p.is_homepage,
        }
        for p in pages_rows
    ]
    bootstrap = {
        "menu": {
            "id": item.id,
            "name": item.name,
            "slug": item.slug,
            "locale": item.locale,
            "description": item.description,
            "items": item.items or [],
        },
        "pages": available_pages,
        "urls": {
            "save": address("menus.update", item.id),
            "index": address("menus.index"),
        },
        "labels": {
            "saved": _("Saved"),
            "saving": _("Saving…"),
            "unsaved": _("Unsaved changes"),
            "save_failed": _("Could not save changes"),
            "empty": _("No links yet. Add a top-level link to start building this menu."),
            "label": _("Label"),
            "label_example": _("e.g. Pricing"),
            "label_required": _("Give this link a label."),
            "link_type": _("Link target"),
            "type_url": _("Custom URL"),
            "type_page": _("Published page"),
            "url": _("URL"),
            "page": _("Page"),
            "new_tab": _("Open in new tab"),
            "add_sublink": _("+ Sublink"),
            "move_up": _("Move up"),
            "move_down": _("Move down"),
            "remove": _("Remove"),
            "select_page": _("Choose a page…"),
            "draft": _("draft"),
        },
    }
    return view(
        "pages::menu_editor",
        {
            "item": item,
            "bootstrap_json": safe_json(bootstrap),
        },
    )


async def update(request: Request) -> Response:
    """Validate and save menu metadata and items, invalidating cached chrome."""
    item_id = parse_positive_int64(request, "menu", "Menu was not found.")
    settings = services_of(Settings)
    try:
        payload = await request.json()
    except Exception:
        payload = None
    if not isinstance(payload, Mapping):
        return json_response({"error": _("Request body must be a JSON object.")}, status=422)

    name = str(payload.get("name") or "").strip()
    slug = normalize_slug(str(payload.get("slug") or "") or name)
    loc = normalize_locale(
        str(payload.get("locale") or "") if payload.get("locale") is not None else None,
        default=settings.default_locale,
    )
    description = str(payload.get("description") or "").strip()[:500]
    error = _validate_meta(name, slug, loc)
    if error:
        return json_response({"error": error}, status=422)

    try:
        items = validate_menu_items(payload.get("items"))
    except MenuValidationError as exc:
        return json_response(exc.payload(), status=422)

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    try:
        async with db.session() as session:
            item = await session.get(PageMenu, item_id)
            if item is None:
                raise NotFoundError("Menu was not found.")
            item.name = name
            item.slug = slug
            item.locale = loc
            item.description = description
            item.items = items
            await session.flush()
    except UniqueViolationError:
        return json_response(
            {"error": _("Another menu already uses this slug in this locale."), "field": "slug"},
            status=422,
        )

    await bump_chrome_cache_generation()
    await emit(MenuSaved(item.id, item.slug, item.locale, action="updated", actor_id=actor_id))
    return json_response(
        {
            "id": item.id,
            "name": item.name,
            "slug": item.slug,
            "locale": item.locale,
            "description": item.description,
            "items": item.items or [],
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
        }
    )


async def destroy(request: Request) -> Response:
    """Delete a navigation menu and invalidate cached chrome."""
    item_id = parse_positive_int64(request, "menu", "Menu was not found.")
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    async with db.session() as session:
        item = await session.get(PageMenu, item_id)
        if item is None:
            raise NotFoundError("Menu was not found.")
        slug, loc = item.slug, item.locale
        await session.delete(item)
    await bump_chrome_cache_generation()
    await emit(MenuSaved(item_id, slug, loc, action="deleted", actor_id=actor_id))
    if request.expects_json():
        return json_response({"deleted": True, "id": item_id})
    request.session.flash("pages_status", _("Menu deleted."))
    return redirect(address("menus.index"), status=303)


def _validate_meta(name: str, slug: str, loc: str) -> str:
    if not name or len(name) > 160:
        return _("Name must be between 1 and 160 characters.")
    if not is_valid_slug(slug) or "/" in slug:
        return _("Use letters, numbers, and hyphens for the menu slug.")
    if not is_valid_locale(loc):
        return _("Enter a valid locale tag like 'en' or 'es'.")
    return ""


async def _find_or_404(request: Request) -> PageMenu:
    item_id = parse_positive_int64(request, "menu", "Menu was not found.")
    async with db.session(read_only=True) as session:
        item = await session.get(PageMenu, item_id)
    if item is None:
        raise NotFoundError("Menu was not found.")
    return item
