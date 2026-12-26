"""Slug redirects management resource: index, store, and destroy."""

from __future__ import annotations

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect

from karu_pages.blocks import is_valid_locale, is_valid_slug, normalize_locale, normalize_slug
from karu_pages.caching import bump_page_cache_generation, forget_page_cache
from karu_pages.models import PageRedirect
from karu_pages.redirects import record_manual_redirect
from karu_pages.settings import Settings
from karu_pages.urls import address, admin_path, parse_positive_int64


async def index(request: Request) -> Response:
    """List recorded slug redirects with pagination."""
    settings = services_of(Settings)
    page_num = max(1, request.query_int("page", 1))
    stmt = sa.select(PageRedirect).order_by(PageRedirect.updated_at.desc(), PageRedirect.id.desc())
    async with db.session(read_only=True) as session:
        paged = await orm.paginate(session, stmt, page=page_num, per_page=settings.per_page)
    return view(
        "pages::redirects",
        {
            "paginator": paged,
            "default_locale": settings.default_locale,
            "admin_path": admin_path(request),
        },
    )


async def store(request: Request) -> Response:
    """Create or update a manual slug redirect."""
    settings = services_of(Settings)
    form = await request.form()
    from_slug = normalize_slug(str(form.get("from_slug") or ""))
    to_slug = normalize_slug(str(form.get("to_slug") or ""))
    loc = normalize_locale(str(form.get("locale") or ""), default=settings.default_locale)
    raw_code = str(form.get("status_code") or "301").strip()
    status_code = 302 if raw_code == "302" else 301

    if not is_valid_slug(from_slug) or not is_valid_slug(to_slug) or from_slug == to_slug:
        request.session.flash("pages_error", _("Enter two distinct valid slugs for a redirect."))
        return redirect(address("redirects.index"), status=303)
    if not is_valid_locale(loc):
        request.session.flash("pages_error", _("Enter a valid locale tag like 'en' or 'es'."))
        return redirect(address("redirects.index"), status=303)

    try:
        async with db.session() as session:
            await record_manual_redirect(
                session,
                locale=loc,
                from_slug=from_slug,
                to_slug=to_slug,
                status_code=status_code,
            )
    except ValueError:
        request.session.flash("pages_error", _("Redirect would create a loop."))
        return redirect(address("redirects.index"), status=303)
    await bump_page_cache_generation()
    request.session.flash("pages_status", _("Redirect saved."))
    return redirect(address("redirects.index"), status=303)


async def destroy(request: Request) -> Response:
    """Remove a slug redirect."""
    redir_id = parse_positive_int64(request, "redirect", "Redirect was not found.")

    async with db.session() as session:
        redir = await session.get(PageRedirect, redir_id)
        if redir is None:
            raise NotFoundError("Redirect was not found.")
        from_slug, loc = redir.from_slug, redir.locale
        await session.delete(redir)
    await forget_page_cache(from_slug, loc)
    request.session.flash("pages_status", _("Redirect deleted."))
    return redirect(address("redirects.index"), status=303)
