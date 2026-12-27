"""Server-side rendering for pages and component blocks, plus page lookup helpers."""

from __future__ import annotations

import inspect
import unicodedata
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from email.utils import format_datetime
from typing import Any
from urllib.parse import urlencode

import sqlalchemy as sa
from karu import db, require_app, services_of
from karu.db import NotFoundError
from karu.i18n import current_locale
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect
from markupsafe import Markup

from karu_pages.blocks import (
    BlockValidationError,
    normalize_locale,
    validate_prop_value,
    video_source_info,
)
from karu_pages.caching import (
    apply_public_cache_headers,
    compute_etag,
    current_generation,
    get_cached_page,
    matches_etag,
    not_modified_response,
    put_cached_page,
)
from karu_pages.chrome import render_public_view, resolve_page_chrome
from karu_pages.components import BlockContext, Component, ComponentRegistry
from karu_pages.forms import form_state, in_language
from karu_pages.limits import render_budget
from karu_pages.models import Page, PageRedirect, PageSnapshot
from karu_pages.mounts import client_mount
from karu_pages.richtext import render_richtext
from karu_pages.settings import Settings
from karu_pages.urls import address, full_address, page_public_url, public_address
from karu_pages.versions import Version, page_versions

_CURRENT_VERSIONS: ContextVar[tuple[Version, ...]] = ContextVar("karu_pages_versions", default=())
_CURRENT_PAGE_SLUG: ContextVar[str] = ContextVar("karu_pages_current_slug", default="")
_CURRENT_PAGE_LOCALE: ContextVar[str] = ContextVar("karu_pages_current_locale", default="")
_CURRENT_PAGE_PATHS: ContextVar[frozenset[str]] = ContextVar(
    "karu_pages_current_paths", default=frozenset()
)
_RENDERED_TYPES: ContextVar[set[str] | None] = ContextVar("karu_pages_rendered_types", default=None)
_CURRENT_FORM_ACTION: ContextVar[Callable[[str], str] | None] = ContextVar(
    "karu_pages_current_form_action", default=None
)

_UNKNOWN_BLOCK_TPL = Markup(
    '<div class="kp-canvas-block kp-canvas-unknown" data-block-id="{id}" data-block-type="{type}">'
    '<div class="kp-unknown-notice">{notice}: {type}</div></div>'
)
_SLOT_TPL = Markup(
    '<div class="kp-slot" data-slot-parent="{parent}" data-slot-name="{name}" '
    'data-slot-label="{label}">{inner}{empty}</div>'
)
_SLOT_EMPTY_TPL = Markup('<div class="kp-slot-empty">{hint}</div>')
_CANVAS_BLOCK_TPL = Markup(
    '<div class="kp-canvas-block" data-block-id="{id}" data-block-type="{type}" '
    'data-block-label="{label}" draggable="true" tabindex="0" role="group" aria-label="{label}">'
    '<div class="kp-block-chrome" data-block-chrome="{id}">'
    '<span class="kp-block-handle" title="{drag_title}">⋮⋮ {label}</span>'
    '<span class="kp-block-actions">'
    '<button type="button" class="kp-mini-btn" data-action="move-up" '
    'aria-label="{move_up}: {label}" title="{move_up}">↑</button>'
    '<button type="button" class="kp-mini-btn" data-action="move-down" '
    'aria-label="{move_down}: {label}" title="{move_down}">↓</button>'
    '<button type="button" class="kp-mini-btn" data-action="duplicate" '
    'aria-label="{duplicate}: {label}" title="{duplicate}">⧉</button>'
    '<button type="button" class="kp-mini-btn kp-mini-danger" data-action="delete" '
    'aria-label="{delete}: {label}" title="{delete}">&times;</button>'
    "</span></div>"
    '<div class="kp-block-body">{body}</div>'
    "</div>"
)


def _resolve_locale(explicit: str | None) -> str:
    if explicit:
        return explicit.strip().lower()
    active = current_locale()
    if active:
        return active.strip().lower()
    return services_of(Settings).default_locale


async def _find_page_in_session(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    slug: str,
    *,
    include_drafts: bool = False,
    locale: str | None = None,
    target_locale: str | None = None,
) -> Page | None:
    settings = services_of(Settings)
    resolved = target_locale if target_locale is not None else _resolve_locale(locale)
    base = sa.select(Page) if include_drafts else Page.published()
    page = (await session.scalars(base.where(Page.slug == slug, Page.locale == resolved))).first()
    if page is not None or locale is not None or resolved == settings.default_locale:
        return page
    return (
        await session.scalars(base.where(Page.slug == slug, Page.locale == settings.default_locale))
    ).first()


async def find_page(
    slug: str,
    *,
    include_drafts: bool = False,
    locale: str | None = None,
) -> Page | None:
    """Return the ``Page`` matching ``slug`` (and optional ``locale``), falling back to default."""
    async with db.session(read_only=True) as session:
        return await _find_page_in_session(
            session, slug, include_drafts=include_drafts, locale=locale
        )


async def find_homepage(*, locale: str | None = None) -> Page | None:
    """Return the published page marked ``is_homepage=True`` for ``locale`` (or default)."""
    settings = services_of(Settings)
    target_locale = _resolve_locale(locale)
    async with db.session(read_only=True) as session:
        page = (
            await session.scalars(
                Page.published(locale=target_locale)
                .where(Page.is_homepage.is_(True))
                .order_by(Page.id.asc())
            )
        ).first()
        if page is not None or locale is not None or target_locale == settings.default_locale:
            return page
        return (
            await session.scalars(
                Page.published(locale=settings.default_locale)
                .where(Page.is_homepage.is_(True))
                .order_by(Page.id.asc())
            )
        ).first()


@contextmanager
def recording_types() -> Generator[set[str]]:
    """Collect the types of the components rendered inside, also in slots and synced sections."""
    types: set[str] = set()
    token = _RENDERED_TYPES.set(types)
    try:
        yield types
    finally:
        _RENDERED_TYPES.reset(token)


@contextmanager
def posting_forms_to(form_action: Callable[[str], str] | None) -> Generator[None]:
    """Post the forms rendered inside, also in a site header or footer, to ``form_action``.

    It gets the id of the block. ``None`` leaves what is in place.
    """
    if form_action is None:
        yield
        return
    token = _CURRENT_FORM_ACTION.set(form_action)
    try:
        yield
    finally:
        _CURRENT_FORM_ACTION.reset(token)


@contextmanager
def _telling_the_locale(locale: str | None) -> Generator[None]:
    """Tell the blocks rendered meanwhile that they belong to a page in ``locale``, if given."""
    if not locale:
        yield
        return
    token = _CURRENT_PAGE_LOCALE.set(locale)
    try:
        yield
    finally:
        _CURRENT_PAGE_LOCALE.reset(token)


async def render_blocks(
    blocks: Sequence[Mapping[str, Any]],
    *,
    editing: bool = False,
    registry: ComponentRegistry | None = None,
    locale: str | None = None,
    form_action: Callable[[str], str] | None = None,
) -> Markup:
    """Render a sequence of block dicts into HTML using the active app's component registry.

    ``locale`` is the language of the page the blocks belong to. Without it, the blocks are
    told the language of the page being rendered, or else of the request. ``form_action``
    optionally resolves the ``action`` URL for built-in ``form`` blocks when blocks are
    rendered outside a ``karu-pages`` ``Page`` (such as a ``karu-content`` entry).
    """
    active_registry = registry or services_of(Settings).registry
    app = require_app("karu_pages")
    with posting_forms_to(form_action), _telling_the_locale(locale), render_budget():
        parts = [
            await _render_block_node(block, active_registry, app=app, editing=editing, depth=0)
            for block in blocks
            if isinstance(block, Mapping)
        ]
    return Markup("\n").join(part for part in parts if part)


async def render_single_block(
    block: Mapping[str, Any],
    *,
    editing: bool = False,
    registry: ComponentRegistry | None = None,
    locale: str | None = None,
) -> Markup:
    """Render a single block dict (including any nested slots) into HTML."""
    active_registry = registry or services_of(Settings).registry
    app = require_app("karu_pages")
    with _telling_the_locale(locale), render_budget():
        return await _render_block_node(block, active_registry, app=app, editing=editing, depth=0)


def _home_url() -> str:
    """Return where the brand in a menu leads, or nothing when no homepage is mounted."""
    settings = services_of(Settings)
    if not settings.mount_homepage:
        return ""
    locale = _page_locale()
    return "/" if locale == settings.default_locale else f"/?{urlencode({'locale': locale})}"


def _menu_paths(slug: str, locale: str, page: Page | None) -> tuple[str, ...]:
    """Return the addresses that mark a menu link as leading to the page being shown."""
    paths = (
        public_address(slug, locale=locale),
        public_address(slug),
        None if page is None else page_public_url(page),
    )
    return tuple(path for path in paths if path)


async def _render_page_with_types(
    page: Page,
    *,
    preview: bool = False,
    template: str | None = None,
    request: Request | None = None,
    preview_label: str | None = None,
) -> tuple[Response, set[str]]:
    settings = services_of(Settings)
    blocks = (page.blocks or []) if preview else page.live_blocks
    rendered_types: set[str] = set()
    slug_tok, loc_tok = _CURRENT_PAGE_SLUG.set(page.slug), _CURRENT_PAGE_LOCALE.set(page.locale)
    types_tok = _RENDERED_TYPES.set(rendered_types)
    all_paths = _menu_paths(page.slug, page.locale, page)
    paths_tok = _CURRENT_PAGE_PATHS.set(frozenset(all_paths))
    versions = await page_versions(page)
    versions_tok = _CURRENT_VERSIONS.set(versions)
    try:
        # The blocks' own texts are in the page's language, whoever asks: the page is cached
        # and shared. A language the app lacks leaves a default one.
        with in_language(page.locale):
            content = await render_blocks(blocks, editing=False, registry=settings.registry)
            if request is not None:
                qs = str(request.query_params)
                current_path = f"{request.path}?{qs}" if qs else request.path
            else:
                current_path = page_public_url(page)
            site_header, site_footer, chrome_types, site_chrome = await resolve_page_chrome(
                page,
                preview=preview,
                current_path=current_path,
                extra_paths=all_paths,
            )
            rendered_types.update(chrome_types)
    finally:
        _CURRENT_VERSIONS.reset(versions_tok)
        _CURRENT_PAGE_PATHS.reset(paths_tok)
        _RENDERED_TYPES.reset(types_tok)
        _CURRENT_PAGE_LOCALE.reset(loc_tok)
        _CURRENT_PAGE_SLUG.reset(slug_tok)

    # A template of the app can have texts of its own. A preview speaks to the editor.
    with nullcontext() if preview else in_language(page.locale):
        resp = render_public_view(
            template or settings.public_template,
            page=page,
            content=content,
            site_header=site_header,
            site_footer=site_footer,
            site_chrome=site_chrome,
            is_preview=preview,
            preview_label=preview_label,
            page_title=page.title if preview else page.live_title,
            page_description=page.description if preview else page.live_description,
            page_og_image=page.og_image if preview else page.live_og_image,
            page_noindex=bool(page.noindex),
            canonical_url=page.canonical_url or ("" if request is None else full_address(page)),
            alternates=() if preview or request is None else _alternates(page, versions),
            rendered_types=rendered_types,
        )
    return resp, rendered_types


def _alternates(page: Page, versions: Sequence[Version]) -> tuple[Version, ...]:
    """Return the versions to name with ``hreflang``: the page's own among them, or none."""
    listed = tuple(version for version in versions if version.address)
    if len(listed) < 2 or not any(version.locale == page.locale for version in listed):
        return ()
    return listed


async def render_page_response(
    page: Page,
    *,
    preview: bool = False,
    template: str | None = None,
    request: Request | None = None,
    preview_label: str | None = None,
) -> Response:
    """Render a ``Page`` model into a complete HTML ``Response``."""
    resp, _ = await _render_page_with_types(
        page, preview=preview, template=template, request=request, preview_label=preview_label
    )
    return resp


async def render_snapshot_preview(
    snapshot: PageSnapshot,
    *,
    template: str | None = None,
) -> Response:
    """Render a stored ``PageSnapshot`` in read-only preview mode."""
    settings = services_of(Settings)
    page = None
    if snapshot.page_id is not None:
        # A snapshot does not record whether its page is the homepage.
        async with db.session(read_only=True) as session:
            page = await session.get(Page, snapshot.page_id)
    paths = _menu_paths(snapshot.slug, snapshot.locale, page)
    paths_tok = _CURRENT_PAGE_PATHS.set(frozenset(paths))
    try:
        with recording_types() as rendered_types:
            content = await render_blocks(
                snapshot.blocks or [],
                editing=False,
                registry=settings.registry,
                locale=snapshot.locale,
            )
            site_header, site_footer, chrome_types, site_chrome = await resolve_page_chrome(
                snapshot, preview=True, extra_paths=paths
            )
            rendered_types.update(chrome_types)
    finally:
        _CURRENT_PAGE_PATHS.reset(paths_tok)
    return render_public_view(
        template or settings.public_template,
        page=snapshot,
        content=content,
        site_header=site_header,
        site_footer=site_footer,
        site_chrome=site_chrome,
        is_preview=True,
        preview_label=f"{_('Snapshot preview')} #{snapshot.id}",
        page_title=snapshot.title,
        page_description=snapshot.description,
        page_og_image=snapshot.og_image,
        page_noindex=True,
        canonical_url="",
        rendered_types=rendered_types,
    )


async def _try_cached_response(
    cache_slug: str,
    target_locale: str,
    request: Request | None,
    cache_ttl: int,
) -> Response | None:
    cached = await get_cached_page(cache_slug, target_locale)
    if cached is None:
        return None
    if "redirect_to" in cached:
        return redirect(str(cached["redirect_to"]), status=int(cached.get("status_code", 301)))
    etag = str(cached["etag"])
    last_mod = cached.get("last_modified")
    if matches_etag(request, etag):
        return not_modified_response(etag=etag, cache_ttl=cache_ttl, last_modified=last_mod)
    resp = Response(
        body=str(cached["html"]).encode("utf-8"),
        status=200,
        media_type="text/html; charset=utf-8",
    )
    return apply_public_cache_headers(resp, etag=etag, cache_ttl=cache_ttl, last_modified=last_mod)


async def render_page(
    slug: str,
    *,
    template: str | None = None,
    request: Request | None = None,
    locale: str | None = None,
) -> Response:
    """Look up a published page by ``slug`` and render it with caching, ETag, and redirects."""
    slug = unicodedata.normalize("NFC", slug)  # how slugs are stored
    settings = services_of(Settings)
    target_locale = _resolve_locale(locale)
    if template is None and settings.cache_ttl > 0:
        hit = await _try_cached_response(slug, target_locale, request, settings.cache_ttl)
        if hit is not None:
            return hit

    generation = await current_generation()
    async with db.session(read_only=True) as session:
        page = await _find_page_in_session(
            session, slug, include_drafts=False, locale=locale, target_locale=target_locale
        )
        redir = (
            None
            if page is not None
            else await _find_redirect_in_session(session, slug, target_locale)
        )

    if page is None:
        if redir is not None:
            dest = public_address(redir.to_slug, locale=redir.locale)
            if dest is not None:
                if template is None and settings.cache_ttl > 0:
                    await put_cached_page(
                        slug,
                        target_locale,
                        {"redirect_to": dest, "status_code": redir.status_code},
                        generation=generation,
                    )
                return redirect(dest, status=redir.status_code)
        raise NotFoundError(f"Page {slug!r} was not found.")

    return await _serve_public_page(
        page,
        cache_slug=slug,
        cache_locale=target_locale,
        generation=generation,
        template=template,
        request=request,
    )


async def render_homepage(
    *,
    template: str | None = None,
    request: Request | None = None,
    locale: str | None = None,
) -> Response:
    """Render the published page flagged ``is_homepage=True`` (with caching & ETag)."""
    settings = services_of(Settings)
    target_locale = _resolve_locale(locale)
    if template is None and settings.cache_ttl > 0:
        hit = await _try_cached_response("__homepage__", target_locale, request, settings.cache_ttl)
        if hit is not None:
            return hit

    generation = await current_generation()
    page = await find_homepage(locale=locale)
    if page is None:
        raise NotFoundError("Homepage was not found.")

    return await _serve_public_page(
        page,
        cache_slug="__homepage__",
        cache_locale=target_locale,
        generation=generation,
        template=template,
        request=request,
    )


async def _serve_public_page(
    page: Page,
    *,
    cache_slug: str,
    cache_locale: str,
    generation: int,
    template: str | None,
    request: Request | None,
) -> Response:
    settings = services_of(Settings)
    resp, rendered_types = await _render_page_with_types(
        page, preview=False, template=template, request=request
    )
    html = resp.body.decode("utf-8") if isinstance(resp.body, (bytes, bytearray)) else ""
    etag = compute_etag(html)
    last_mod = format_datetime(page.updated_at, usegmt=True) if page.updated_at else None
    cache_ttl = settings.cache_ttl
    if not all(settings.registry.cacheable(name) for name in rendered_types):
        # Its content changes without the page being saved: keep no copy and have browsers
        # and proxies ask again, which the ETag keeps cheap.
        cache_ttl, last_mod = 0, None
    if template is None and cache_ttl > 0:
        await put_cached_page(
            cache_slug,
            cache_locale,
            {"html": html, "etag": etag, "last_modified": last_mod},
            generation=generation,
        )
    if matches_etag(request, etag):
        return not_modified_response(etag=etag, cache_ttl=cache_ttl, last_modified=last_mod)
    return apply_public_cache_headers(resp, etag=etag, cache_ttl=cache_ttl, last_modified=last_mod)


async def _find_redirect_in_session(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    slug: str,
    target_locale: str,
) -> PageRedirect | None:
    default_locale = services_of(Settings).default_locale
    locales = (
        (target_locale,) if target_locale == default_locale else (target_locale, default_locale)
    )
    stmt = sa.select(PageRedirect).where(
        PageRedirect.from_slug == slug, PageRedirect.locale.in_(locales)
    )
    rows = list((await session.scalars(stmt)).all())
    by_loc = {r.locale: r for r in rows}
    return by_loc.get(target_locale) or by_loc.get(default_locale)


async def _render_block_node(
    raw_block: Mapping[str, Any],
    registry: ComponentRegistry,
    *,
    app: Any,  # noqa: ANN401 - Karu App
    editing: bool,
    depth: int,
) -> Markup:
    if depth > 6:
        return Markup("")
    block_type = raw_block.get("type")
    if not isinstance(block_type, str):
        return Markup("")
    component = registry.get(block_type)
    if component is None:
        if editing:
            return _UNKNOWN_BLOCK_TPL.format(
                id=str(raw_block.get("id", "")),
                type=block_type,
                notice=_("Unknown component"),
            )
        return Markup("")

    with render_budget() as budget:
        if not budget.start_block():
            return (
                Markup('<div class="kp-synced-placeholder">{}</div>').format(
                    _("Too many or too large blocks: the rest is left out.")
                )
                if editing
                else Markup("")
            )
        room = budget.chars
        html = await _render_known_block(
            component, raw_block, registry, app=app, editing=editing, depth=depth
        )
        # What the block shows of others is part of it, so it is counted once.
        budget.chars = room - len(html)
    return html


async def _render_known_block(
    component: Component,
    raw_block: Mapping[str, Any],
    registry: ComponentRegistry,
    *,
    app: Any,  # noqa: ANN401 - Karu App
    editing: bool,
    depth: int,
) -> Markup:
    tracked = _RENDERED_TYPES.get()
    if tracked is not None:
        tracked.add(component.type)

    raw_id = raw_block.get("id")
    block_id = raw_id if isinstance(raw_id, str) and raw_id else ""
    clean_props: Mapping[str, Any] = _sanitize_render_props(component, raw_block.get("props"))
    raw_slots = raw_block.get("slots")
    clean_slots: Mapping[str, Any] = raw_slots if isinstance(raw_slots, Mapping) else {}

    rendered_slots: dict[str, Markup] = {}
    for slot in component.slots:
        slot_children = clean_slots.get(slot.name, [])
        if not isinstance(slot_children, list):
            slot_children = []
        rendered_children = [
            await _render_block_node(child, registry, app=app, editing=editing, depth=depth + 1)
            for child in slot_children
            if isinstance(child, Mapping)
        ]
        inner = Markup("\n").join(rendered_children)
        if editing:
            empty_hint = (
                _SLOT_EMPTY_TPL.format(hint=_("Drop blocks here"))
                if not slot_children
                else Markup("")
            )
            rendered_slots[slot.name] = _SLOT_TPL.format(
                parent=block_id,
                name=slot.name,
                label=_(slot.label),
                inner=inner,
                empty=empty_hint,
            )
        else:
            rendered_slots[slot.name] = inner

    body = await _invoke_component(
        component, block_id, clean_props, rendered_slots, app=app, editing=editing
    )
    if not editing:
        return body

    return _CANVAS_BLOCK_TPL.format(
        id=block_id,
        type=component.type,
        label=_(component.label),
        drag_title=_("Drag to reorder"),
        move_up=_("Move up"),
        move_down=_("Move down"),
        duplicate=_("Duplicate"),
        delete=_("Delete"),
        body=body,
    )


def _embed_video_helper(raw_url: str) -> dict[str, str] | None:
    return video_source_info(raw_url, services_of(Settings).allowed_embed_hosts)


def _form_action_url(block_id: str) -> str:
    custom_action = _CURRENT_FORM_ACTION.get()
    if custom_action is not None:
        return custom_action(block_id)
    slug, settings = _CURRENT_PAGE_SLUG.get(), services_of(Settings)
    if not slug or settings.public_path is None:
        return "#"
    url = address("public.forms.store", form_id=block_id, slug=slug)
    # Always: without it, the visitor's browser language would choose which page is posted to.
    page_loc = _CURRENT_PAGE_LOCALE.get() or settings.default_locale
    return f"{url}?{urlencode({'locale': page_loc})}"


async def _invoke_component(
    component: Component,
    block_id: str,
    props: Mapping[str, Any],
    slots: Mapping[str, Markup],
    *,
    app: Any,  # noqa: ANN401 - Karu App
    editing: bool,
) -> Markup:
    if component.render is not None:
        ctx = BlockContext(
            block_id=block_id,
            type=component.type,
            props=props,
            slots=slots,
            editing=editing,
            locale=_page_locale(),
        )
        rendered = component.render(ctx)
        if inspect.isawaitable(rendered):
            rendered = await rendered
        return rendered if isinstance(rendered, Markup) else Markup.escape(str(rendered))

    if component.template is None:
        return Markup("")
    html = app.views.render(
        component.template,
        {
            "block_id": block_id,
            "block_type": component.type,
            "props": props,
            "slots": slots,
            "editing": editing,
            "page_locale": _page_locale(),
            "paragraphs": _split_paragraphs,
            "client_mount": client_mount,
            "render_richtext": render_richtext,
            "embed_video_info": _embed_video_helper,
            "form_action_url": _form_action_url,
            "form_state": form_state,
            "home_url": _home_url(),
            "current_paths": _CURRENT_PAGE_PATHS.get(),
            "language_versions": _CURRENT_VERSIONS.get(),
        },
    )
    return Markup(html)  # noqa: S704 - Jinja2 autoescaped template output


def _page_locale() -> str:
    """Return the language of the page whose blocks are being rendered."""
    return normalize_locale(_CURRENT_PAGE_LOCALE.get() or current_locale())


def _split_paragraphs(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n").strip()
    return (
        [chunk.strip() for chunk in normalized.split("\n\n") if chunk.strip()] if normalized else []
    )


def _sanitize_render_props(component: Component, raw_props: Any) -> dict[str, Any]:  # noqa: ANN401
    if not isinstance(raw_props, Mapping):
        return component.default_props()
    cleaned: dict[str, Any] = {}
    for prop in component.props:
        if prop.name in raw_props:
            try:
                cleaned[prop.name] = validate_prop_value(prop, raw_props[prop.name], component.type)
                continue
            except BlockValidationError:
                pass
        cleaned[prop.name] = prop.default_value()
    return cleaned
