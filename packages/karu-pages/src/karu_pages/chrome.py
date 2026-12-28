"""Site headers, footers, and navigation menus: cached SSR resolution plus #287 region fallback."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from typing import Any

import sqlalchemy as sa
from karu import dates, db, require_app, services_of
from karu.i18n import current_locale
from karu.i18n import gettext as _
from markupsafe import Markup

from karu_pages.blocks import normalize_slug
from karu_pages.chrome_cache import cached_chrome_lookup
from karu_pages.forms import _STATE as _FORM_STATE
from karu_pages.forms import in_language
from karu_pages.models import Page, PageMenu, SiteChrome, SyncedBlock
from karu_pages.navigation import (
    CHROME_KINDS,
    collect_menu_slugs_from_blocks,
    mark_active_links,
    resolve_menu_record,
)
from karu_pages.settings import Settings

SITE_HEADER = "site-header"
SITE_FOOTER = "site-footer"
REGIONS = (SITE_HEADER, SITE_FOOTER)
# A synced-section region's slug, alone or with a language code after it.
_REGION = re.compile(rf"(?:{'|'.join(REGIONS)})(?:-[a-z]{{2,3}}(?:-[a-z0-9]{{2,8}})*)?")

_DEFAULT_SENTINEL = "__default__"
_INCLUDE_DRAFT_MENUS: ContextVar[bool] = ContextVar("karu_pages_include_draft_menus", default=False)


_PER_PAGE_TYPES = frozenset({"form", "languages"})


def is_region(slug: str) -> bool:
    """Return whether a synced section with ``slug`` acts as a fallback site header or footer."""
    return _REGION.fullmatch(slug) is not None


def region_slugs(region: str, locale: str) -> tuple[str, str]:
    """Return the synced-section slugs that can fill ``region`` in ``locale``, best first."""
    return normalize_slug(f"{region}-{locale.replace('_', '-')}"), region


async def load_regions(locale: str) -> dict[str, list[dict[str, Any]]]:
    """Return fallback ``SyncedBlock`` region blocks (``site-header`` / ``site-footer``)."""
    wanted = [slug for region in REGIONS for slug in region_slugs(region, locale)]
    stmt = sa.select(SyncedBlock).where(SyncedBlock.slug.in_(wanted))
    async with db.session(read_only=True) as session:
        found = {item.slug: item.blocks or [] for item in (await session.scalars(stmt)).all()}
    return {
        region: next((found[slug] for slug in region_slugs(region, locale) if slug in found), [])
        for region in REGIONS
    }


def include_draft_menus() -> bool:
    """Return whether menu blocks should include unpublished draft pages in the current render."""
    return _INCLUDE_DRAFT_MENUS.get()


def _resolve_locale(explicit: str | None) -> str:
    if explicit:
        return explicit.strip().lower()
    active = current_locale()
    if active:
        return active.strip().lower()
    return services_of(Settings).default_locale


async def _find_menu_model(slug: str, target_locale: str, default_locale: str) -> PageMenu | None:
    locales = (
        (target_locale,) if target_locale == default_locale else (target_locale, default_locale)
    )
    stmt = sa.select(PageMenu).where(PageMenu.slug == slug, PageMenu.locale.in_(locales))
    async with db.session(read_only=True) as session:
        rows = list((await session.scalars(stmt)).all())
    by_loc = {row.locale: row for row in rows}
    return by_loc.get(target_locale) or by_loc.get(default_locale)


async def _find_chrome_models_by_locale(
    kind: str,
    slug: str | None,
    target_locale: str,
    default_locale: str,
) -> dict[str, SiteChrome]:
    locales = (
        (target_locale,) if target_locale == default_locale else (target_locale, default_locale)
    )
    stmt = sa.select(SiteChrome).where(SiteChrome.kind == kind, SiteChrome.locale.in_(locales))
    if slug is None:
        stmt = stmt.where(SiteChrome.is_default.is_(True)).order_by(SiteChrome.id.asc())
    else:
        stmt = stmt.where(SiteChrome.slug == slug)
    async with db.session(read_only=True) as session:
        rows = list((await session.scalars(stmt)).all())
    by_loc: dict[str, SiteChrome] = {}
    for row in rows:
        by_loc.setdefault(row.locale, row)
    return by_loc


async def _find_fallback_synced_by_slug(kind: str, locale: str) -> dict[str, SyncedBlock]:
    region = SITE_HEADER if kind == "header" else SITE_FOOTER
    candidates = region_slugs(region, locale)
    stmt = sa.select(SyncedBlock).where(SyncedBlock.slug.in_(candidates))
    async with db.session(read_only=True) as session:
        return {item.slug: item for item in (await session.scalars(stmt)).all()}


async def get_menu(
    slug: str,
    *,
    locale: str | None = None,
    include_drafts: bool = False,
) -> dict[str, Any] | None:
    """Return a cached, SSR-ready resolved menu dict by ``slug`` (with locale fallback)."""
    clean_slug = normalize_slug(slug)
    if not clean_slug:
        return None
    settings = services_of(Settings)
    target_locale = _resolve_locale(locale)

    async def _load() -> dict[str, Any] | None:
        menu = await _find_menu_model(clean_slug, target_locale, settings.default_locale)
        if menu is None:
            return None
        return await resolve_menu_record(
            menu,
            locale=target_locale,
            default_locale=settings.default_locale,
            include_drafts=include_drafts,
        )

    if include_drafts:
        return await _load()
    return await cached_chrome_lookup("menu", target_locale, clean_slug, _load)


async def render_menu(
    slug: str,
    *,
    locale: str | None = None,
    current_path: str | None = None,
    aria_label: str | None = None,
    variant: str = "navbar",
    include_drafts: bool = False,
) -> Markup:
    """Return pre-rendered, cached ``<nav>`` HTML for ``slug`` with optional active-link state."""
    clean_slug = normalize_slug(slug)
    if not clean_slug:
        return Markup("")
    clean_variant = variant if variant in ("navbar", "footer", "inline") else "navbar"
    target_locale = _resolve_locale(locale)
    label_key = (aria_label or "").strip()

    async def _render() -> str:
        resolved = await get_menu(clean_slug, locale=target_locale, include_drafts=include_drafts)
        if resolved is None or not resolved["items"]:
            return ""
        app = require_app("karu_pages")
        with in_language(target_locale):
            return app.views.render(
                "pages::blocks/nav_menu",
                {
                    "menu": resolved,
                    "items": resolved["items"],
                    "variant": clean_variant,
                    "aria_label": label_key or resolved["name"] or _("Navigation"),
                    "editing": include_drafts,
                },
            )

    if include_drafts:
        html = await _render()
    else:
        cache_key = f"{clean_variant}:{clean_slug}:{label_key}"
        html = await cached_chrome_lookup("menu_html", target_locale, cache_key, _render)
    return mark_active_links(html, current_path)


async def _render_chrome_blocks(
    blocks: Sequence[Mapping[str, Any]],
    *,
    kind: str,
    slug: str,
    locale: str,
    include_drafts: bool,
) -> tuple[str, list[str]]:
    from karu_pages.renderer import (
        _CURRENT_PAGE_LOCALE,
        _CURRENT_PAGE_PATHS,
        _RENDERED_TYPES,
        render_blocks,
    )

    settings = services_of(Settings)
    rendered_types: set[str] = set()
    loc_tok = _CURRENT_PAGE_LOCALE.set(locale)
    paths_tok = _CURRENT_PAGE_PATHS.set(frozenset())
    types_tok = _RENDERED_TYPES.set(rendered_types)
    draft_tok = _INCLUDE_DRAFT_MENUS.set(include_drafts)
    try:
        with in_language(locale):
            inner = await render_blocks(blocks, editing=False, registry=settings.registry)
    finally:
        _INCLUDE_DRAFT_MENUS.reset(draft_tok)
        _RENDERED_TYPES.reset(types_tok)
        _CURRENT_PAGE_PATHS.reset(paths_tok)
        _CURRENT_PAGE_LOCALE.reset(loc_tok)
    if not inner:
        return "", sorted(rendered_types)
    tag = "header" if kind == "header" else "footer"
    cls = "kp-page kp-site-header" if kind == "header" else "kp-page kp-site-footer"
    wrapped = Markup('<{tag} class="{cls}" data-chrome-slug="{slug}">{inner}</{tag}>').format(
        tag=tag,
        cls=cls,
        slug=slug,
        inner=inner,
    )
    return str(wrapped), sorted(rendered_types)


async def _resolve_chrome_source(
    kind: str,
    slug: str | None,
    *,
    locale: str,
    default_locale: str,
) -> tuple[str, int, str, str, str, bool, list[dict[str, Any]]] | None:
    """Resolve exact SiteChrome, exact SyncedBlock, default SiteChrome, then generic SyncedBlock."""
    by_loc = await _find_chrome_models_by_locale(kind, slug, locale, default_locale)
    exact = by_loc.get(locale)
    if exact is not None:
        return (
            "chrome",
            exact.id,
            exact.name,
            exact.slug,
            exact.locale,
            exact.is_default,
            exact.blocks or [],
        )

    if slug is not None:
        fallback_rec = by_loc.get(default_locale)
        if fallback_rec is None:
            return None
        return (
            "chrome",
            fallback_rec.id,
            fallback_rec.name,
            fallback_rec.slug,
            fallback_rec.locale,
            fallback_rec.is_default,
            fallback_rec.blocks or [],
        )

    region = SITE_HEADER if kind == "header" else SITE_FOOTER
    loc_slug, generic_slug = region_slugs(region, locale)
    synced_by_slug = await _find_fallback_synced_by_slug(kind, locale)
    if loc_slug in synced_by_slug:
        fb = synced_by_slug[loc_slug]
        return "synced_block", fb.id, fb.name, fb.slug, locale, True, fb.blocks or []

    default_rec = by_loc.get(default_locale)
    if default_rec is not None:
        return (
            "chrome",
            default_rec.id,
            default_rec.name,
            default_rec.slug,
            default_rec.locale,
            default_rec.is_default,
            default_rec.blocks or [],
        )

    if generic_slug in synced_by_slug:
        fb = synced_by_slug[generic_slug]
        return "synced_block", fb.id, fb.name, fb.slug, locale, True, fb.blocks or []
    return None


async def _load_and_render_chrome(
    kind: str,
    slug: str | None,
    *,
    locale: str,
    default_locale: str,
    include_drafts: bool,
) -> tuple[dict[str, Any], str] | None:
    resolved_src = await _resolve_chrome_source(
        kind, slug, locale=locale, default_locale=default_locale
    )
    if resolved_src is None:
        return None
    source, rec_id, rec_name, rec_slug, rec_locale, is_default, blocks = resolved_src

    menu_slugs = collect_menu_slugs_from_blocks(blocks)
    menus: dict[str, dict[str, Any]] = {}
    for m_slug in menu_slugs:
        resolved = await get_menu(m_slug, locale=locale, include_drafts=include_drafts)
        if resolved is not None:
            menus[m_slug] = resolved

    html, rendered_types = await _render_chrome_blocks(
        blocks,
        kind=kind,
        slug=rec_slug,
        locale=locale,
        include_drafts=include_drafts,
    )
    registry = services_of(Settings).registry
    uncacheable = not all(registry.cacheable(name) for name in rendered_types)
    # A form posts to its page, and the language links lead to the page's own versions.
    # The name is from when only forms did: copies cached by an earlier release have it.
    has_form = not _PER_PAGE_TYPES.isdisjoint(rendered_types)
    payload = {
        "id": rec_id,
        "kind": kind,
        "name": rec_name,
        "slug": rec_slug,
        "locale": rec_locale,
        "is_default": is_default,
        "source": source,
        "blocks": blocks,
        "menus": menus,
        "rendered_types": rendered_types,
        "has_form": has_form,
        "uncacheable": uncacheable,
        # Never share dynamic (cache=False) or page-scoped HTML across pages/visitors.
        "html": "" if (uncacheable or has_form) else html,
    }
    return payload, html


async def _get_chrome(
    kind: str,
    slug: str | None = None,
    *,
    locale: str | None = None,
    include_drafts: bool = False,
    render_html: bool = True,
) -> dict[str, Any] | None:
    if kind not in CHROME_KINDS:
        return None
    if slug == "":
        return None
    clean_slug = None if slug is None else normalize_slug(slug)
    if slug is not None and not clean_slug:
        return None
    settings = services_of(Settings)
    target_locale = _resolve_locale(locale)
    fresh_html: list[str] = []
    showing_form_state = _FORM_STATE.get() is not None

    async def _load() -> dict[str, Any] | None:
        loaded = await _load_and_render_chrome(
            kind,
            clean_slug,
            locale=target_locale,
            default_locale=settings.default_locale,
            include_drafts=include_drafts,
        )
        if loaded is None:
            return None
        cached_payload, raw_html = loaded
        fresh_html.append(raw_html)
        return cached_payload

    if include_drafts or showing_form_state:
        payload = await _load()
    else:
        year = dates.now().year
        key = f"{kind}:{clean_slug or _DEFAULT_SENTINEL}:{year}"
        payload = await cached_chrome_lookup("chrome", target_locale, key, _load)

    if payload is None:
        return None
    needs_live_html = render_html and (
        ((payload.get("uncacheable") or payload.get("has_form")) and not payload.get("html"))
        or (showing_form_state and payload.get("has_form"))
    )
    if needs_live_html:
        if fresh_html:
            html = fresh_html[0]
        else:
            html, _ = await _render_chrome_blocks(
                payload.get("blocks") or [],
                kind=kind,
                slug=str(payload["slug"]),
                locale=target_locale,
                include_drafts=include_drafts,
            )
        payload = {**payload, "html": html}
    return payload


async def get_header(
    slug: str | None = None,
    *,
    locale: str | None = None,
    include_drafts: bool = False,
) -> dict[str, Any] | None:
    """Return cached, SSR-ready header data and HTML (``slug=None`` uses locale default)."""
    return await _get_chrome("header", slug, locale=locale, include_drafts=include_drafts)


async def get_footer(
    slug: str | None = None,
    *,
    locale: str | None = None,
    include_drafts: bool = False,
) -> dict[str, Any] | None:
    """Return cached, SSR-ready footer data and HTML (``slug=None`` uses locale default)."""
    return await _get_chrome("footer", slug, locale=locale, include_drafts=include_drafts)


async def render_header(
    slug: str | None = None,
    *,
    locale: str | None = None,
    current_path: str | None = None,
    include_drafts: bool = False,
) -> Markup:
    """Return pre-rendered, cached ``<header>`` HTML with optional active-link highlighting."""
    data = await get_header(slug, locale=locale, include_drafts=include_drafts)
    if data is None or not data.get("html"):
        return Markup("")
    return mark_active_links(str(data["html"]), current_path)


async def render_footer(
    slug: str | None = None,
    *,
    locale: str | None = None,
    current_path: str | None = None,
    include_drafts: bool = False,
) -> Markup:
    """Return pre-rendered, cached ``<footer>`` HTML with optional active-link highlighting."""
    data = await get_footer(slug, locale=locale, include_drafts=include_drafts)
    if data is None or not data.get("html"):
        return Markup("")
    return mark_active_links(str(data["html"]), current_path)


async def get_site_chrome(
    *,
    header: str | None = None,
    footer: str | None = None,
    locale: str | None = None,
    current_path: str | None = None,
    include_drafts: bool = False,
) -> dict[str, Any]:
    """Return cached header, footer, and resolved menus in one SSR/Inertia-friendly dict."""
    target_locale = _resolve_locale(locale)
    header_data = await get_header(header, locale=target_locale, include_drafts=include_drafts)
    footer_data = await get_footer(footer, locale=target_locale, include_drafts=include_drafts)
    menus: dict[str, dict[str, Any]] = {}
    if header_data:
        menus.update(header_data.get("menus") or {})
        header_data = {
            **header_data,
            "html": str(mark_active_links(header_data.get("html") or "", current_path)),
        }
    if footer_data:
        menus.update(footer_data.get("menus") or {})
        footer_data = {
            **footer_data,
            "html": str(mark_active_links(footer_data.get("html") or "", current_path)),
        }
    return {
        "locale": target_locale,
        "header": header_data,
        "footer": footer_data,
        "menus": menus,
    }


async def resolve_page_chrome(
    page: Page | Any,  # noqa: ANN401 - Page or PageSnapshot
    *,
    preview: bool = False,
    current_path: str | None = None,
    extra_paths: Sequence[str] = (),
) -> tuple[Markup, Markup, set[str], dict[str, Any]]:
    """Resolve header HTML, footer HTML, component types, and structured chrome for a page."""
    header_ref: str | None = getattr(page, "header_slug", None)
    footer_ref: str | None = getattr(page, "footer_slug", None)
    page_locale: str = getattr(page, "locale", None) or services_of(Settings).default_locale

    header_data = await get_header(header_ref, locale=page_locale, include_drafts=preview)
    footer_data = await get_footer(footer_ref, locale=page_locale, include_drafts=preview)

    rendered_types: set[str] = set()
    header_html = Markup("")
    footer_html = Markup("")
    menus: dict[str, dict[str, Any]] = {}
    if header_data:
        rendered_types.update(header_data.get("rendered_types") or ())
        header_html = mark_active_links(
            header_data.get("html") or "", current_path, extra_paths=extra_paths
        )
        menus.update(header_data.get("menus") or {})
    if footer_data:
        rendered_types.update(footer_data.get("rendered_types") or ())
        footer_html = mark_active_links(
            footer_data.get("html") or "", current_path, extra_paths=extra_paths
        )
        menus.update(footer_data.get("menus") or {})

    summary = {
        "locale": page_locale,
        "header": header_data,
        "footer": footer_data,
        "menus": menus,
    }
    return header_html, footer_html, rendered_types, summary


async def resolve_page_chrome_blocks(page: Page | Any) -> list[list[dict[str, Any]]]:  # noqa: ANN401
    """Return resolved header and footer block lists for ``page`` without re-rendering HTML."""
    header_ref: str | None = getattr(page, "header_slug", None)
    footer_ref: str | None = getattr(page, "footer_slug", None)
    page_locale: str = getattr(page, "locale", None) or services_of(Settings).default_locale
    regions: list[list[dict[str, Any]]] = []
    for kind, ref in (("header", header_ref), ("footer", footer_ref)):
        data = await _get_chrome(
            kind, ref, locale=page_locale, include_drafts=False, render_html=False
        )
        if data is not None and isinstance(data.get("blocks"), list):
            regions.append(data["blocks"])
    return regions


async def list_chrome_options(locale: str) -> dict[str, list[dict[str, Any]]]:
    """Return available named headers and footers for the Page Inspector dropdowns."""
    default_locale = services_of(Settings).default_locale
    locales = (locale,) if locale == default_locale else (locale, default_locale)
    stmt = (
        sa.select(SiteChrome)
        .where(SiteChrome.locale.in_(locales))
        .order_by(SiteChrome.is_default.desc(), SiteChrome.name.asc(), SiteChrome.id.asc())
    )
    async with db.session(read_only=True) as session:
        rows = list((await session.scalars(stmt)).all())

    by_kind: dict[str, dict[str, SiteChrome]] = {"header": {}, "footer": {}}
    for row in rows:
        if row.kind not in by_kind:
            continue
        existing = by_kind[row.kind].get(row.slug)
        if existing is None or row.locale == locale:
            by_kind[row.kind][row.slug] = row

    result: dict[str, list[dict[str, Any]]] = {"header": [], "footer": []}
    for kind in CHROME_KINDS:
        items = sorted(
            by_kind[kind].values(),
            key=lambda item: (not item.is_default, item.name.lower(), item.id),
        )
        result[kind] = [
            {
                "id": item.id,
                "name": item.name,
                "slug": item.slug,
                "locale": item.locale,
                "is_default": item.is_default,
            }
            for item in items
        ]
    return result


def render_public_view(
    template: str,
    *,
    page: Any,  # noqa: ANN401
    content: Markup,
    site_header: Markup,
    site_footer: Markup,
    site_chrome: dict[str, Any],
    is_preview: bool,
    preview_label: str | None,
    preview_back_url: str | None = None,
    page_title: str,
    page_description: str,
    page_og_image: str,
    page_noindex: bool,
    canonical_url: str,
    alternates: Sequence[Any] = (),
    rendered_types: set[str],
) -> Any:  # noqa: ANN401 - karu.web.Response
    """Build the rendered public/preview HTML response with chrome and on-demand assets."""
    from karu.view import view

    extra_css, extra_js = services_of(Settings).assets_for_types(rendered_types)
    return view(
        template,
        {
            "page": page,
            "content": content,
            "site_header": site_header,
            "site_footer": site_footer,
            "site_chrome": site_chrome,
            "is_preview": is_preview,
            "preview_label": preview_label,
            "preview_back_url": preview_back_url,
            "page_title": page_title,
            "page_description": page_description,
            "page_og_image": page_og_image,
            "page_noindex": page_noindex,
            "page_locale": page.locale,
            "page_status": page.status,
            "canonical_url": canonical_url,
            "alternates": alternates,
            "extra_stylesheets": extra_css,
            "extra_scripts": extra_js,
        },
    )
