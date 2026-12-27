"""Slug redirects management resource: index, store, and destroy."""

from __future__ import annotations

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.db import NotFoundError
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect
from sqlalchemy.ext.asyncio import AsyncSession

from karu_pages.blocks import is_valid_locale, is_valid_slug, normalize_locale, normalize_slug
from karu_pages.caching import bump_page_cache_generation
from karu_pages.models import Page, PageRedirect
from karu_pages.redirects import record_manual_redirect, redirect_from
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
            "prefix": _shown("", settings),
            "admin_path": admin_path(request),
        },
    )


async def store(request: Request) -> Response:
    """Create or update a manual redirect from one page address to an existing one."""
    settings = services_of(Settings)
    form = await request.form()
    from_slug = _typed_slug(str(form.get("from_slug") or ""), settings)
    to_slug = _typed_slug(str(form.get("to_slug") or ""), settings)
    loc = normalize_locale(str(form.get("locale") or ""), default=settings.default_locale)
    raw_code = str(form.get("status_code") or "301").strip()
    status_code = 302 if raw_code == "302" else 301

    if not is_valid_slug(from_slug) or not is_valid_slug(to_slug) or from_slug == to_slug:
        request.session.flash("pages_error", _("Enter two distinct valid slugs for a redirect."))
        return redirect(address("redirects.index"), status=303)
    if not is_valid_locale(loc):
        request.session.flash("pages_error", _("Enter a valid locale tag like 'en' or 'es'."))
        return redirect(address("redirects.index"), status=303)

    old, new = _shown(from_slug, settings), _shown(to_slug, settings)
    try:
        async with db.session() as session:
            pages = await _page_statuses(
                session, (from_slug, to_slug), (loc, settings.default_locale)
            )
            if pages.get((loc, from_slug)) == "published":
                request.session.flash(
                    "pages_error",
                    _(
                        "A published page is at {address}, so a redirect from there would never "
                        "be used.",
                        address=old,
                    ),
                )
                return redirect(address("redirects.index"), status=303)
            status = pages.get((loc, to_slug)) or pages.get((settings.default_locale, to_slug))
            previous = await redirect_from(session, locale=loc, from_slug=from_slug)
            if (
                status is None
                and await redirect_from(session, locale=loc, from_slug=to_slug) is None
            ):
                request.session.flash(
                    "pages_error",
                    _("There is no page at {address}. Nothing was saved.", address=new),
                )
                return redirect(address("redirects.index"), status=303)
            replaced = None if previous is None else previous.to_slug
            final = await record_manual_redirect(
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
    message = _("Redirect saved.")
    if replaced is not None and replaced != final:
        message += " " + _(
            "It replaces the one from {old} to {new}.", old=old, new=_shown(replaced, settings)
        )
    if status is not None and status != "published":
        message += " " + _(
            "{address} isn't published yet: visitors get an error there until it is.", address=new
        )
    request.session.flash("pages_status", message)
    return redirect(address("redirects.index"), status=303)


def _typed_slug(value: str, settings: Settings) -> str:
    """Return the slug in ``value``, which may be typed with the path pages are served under."""
    value = value.strip()
    if settings.public_path and value.startswith(f"{settings.public_path}/"):
        value = value.removeprefix(settings.public_path)
    return normalize_slug(value)


def _shown(slug: str, settings: Settings) -> str:
    return f"{settings.public_path or ''}/{slug}"


async def _page_statuses(
    session: AsyncSession, slugs: tuple[str, ...], locales: tuple[str, ...]
) -> dict[tuple[str, str], str]:
    rows = await session.execute(
        sa.select(Page.locale, Page.slug, Page.status).where(
            Page.slug.in_(slugs), Page.locale.in_(locales)
        )
    )
    return {(locale, slug): status for locale, slug, status in rows}


async def destroy(request: Request) -> Response:
    """Remove a slug redirect."""
    redir_id = parse_positive_int64(request, "redirect", "Redirect was not found.")

    async with db.session() as session:
        redir = await session.get(PageRedirect, redir_id)
        if redir is None:
            raise NotFoundError("Redirect was not found.")
        await session.delete(redir)
    await bump_page_cache_generation()
    request.session.flash("pages_status", _("Redirect deleted."))
    return redirect(address("redirects.index"), status=303)
