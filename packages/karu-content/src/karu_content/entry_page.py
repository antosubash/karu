"""What the public pages show of an entry, for the reader handlers and the studio's previews."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from urllib.parse import urlencode

from karu import db, services_of
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response
from karu_pages import render_blocks
from karu_pages.renderer import recording_types
from karu_pages.settings import Settings as PagesSettings

from karu_content.collections import Collection
from karu_content.languages import in_content_language
from karu_content.markdown import render_markdown
from karu_content.models import ContentEntry, ContentTag
from karu_content.page_head import entry_head, language_name
from karu_content.settings import Settings
from karu_content.site_chrome import builder_assets, forms_of, site_chrome
from karu_content.urls import address, collection_index_url, entry_absolute_url


def public_chrome(request: Request, collection: Collection, locale: str = "") -> dict[str, Any]:
    """Return what every public page shows. ``locale`` is the language its feeds are in."""
    settings = services_of(Settings)
    return {
        "brand": services_of(Settings).brand_of(request.app),
        "collections": settings.collections,
        "collection": collection,
        "enable_newsletter": settings.enable_newsletter,
        "newsletter_action": (
            address("public.newsletter.subscribe") if settings.enable_newsletter else None
        ),
        "rss_url": _feed_address(collection, "rss", locale),
        "atom_url": _feed_address(collection, "atom", locale),
        "collection_url": collection_index_url(collection),
    }


def _feed_address(collection: Collection, kind: str, locale: str) -> str | None:
    if not collection.feeds:
        return None
    path = address(f"public.{collection.slug}.{kind}")
    if locale and locale != services_of(Settings).default_locale:
        return f"{path}?{urlencode({'locale': locale})}"
    return path


async def render_entry_response(
    request: Request,
    collection: Collection,
    entry: ContentEntry,
    tags: Sequence[ContentTag],
    *,
    preview: dict[str, str] | None = None,
) -> tuple[Response, set[str]]:
    """Render a public ``ContentEntry`` view with ``form_action`` wired for embedded forms.

    The whole page is in the language of the entry, as a builder page is in its own. Also returns
    the types of the builder blocks on it, the site header and footer included. ``preview``
    is the editor's notice on a page shown to them alone, which search engines are not told of.
    """
    async with db.session(read_only=True) as session:
        translations = list(
            await session.scalars(
                ContentEntry.published(collection_slug=collection.slug)
                .where(ContentEntry.slug == entry.slug)
                .with_only_columns(ContentEntry.locale)
                .order_by(ContentEntry.locale)
            )
        )
    languages = [
        (code, entry_absolute_url(entry, collection, locale=code) or "", language_name(code))
        for code in translations
        if len(translations) > 1 and not preview
    ]

    with in_content_language(entry.locale):
        form_action = forms_of(collection, entry.slug, locale=entry.locale)
        types: set[str] = set()
        if entry.is_visual:
            pages_settings = services_of(PagesSettings)
            with recording_types() as types:
                body_html = await render_blocks(
                    entry.blocks or [],
                    editing=False,
                    registry=pages_settings.registry,
                    locale=entry.locale,
                    form_action=form_action,
                )
        else:
            body_html = render_markdown(entry.body_markdown)

        chrome, chrome_types = await site_chrome(
            request, locale=entry.locale, form_action=form_action
        )
        types = types | chrome_types
        assets = builder_assets(types)
        response = view(
            "content::public/show",
            {
                **public_chrome(request, collection, entry.locale),
                "languages": languages,
                "current_language": entry.locale,
                "page_head": None
                if preview
                else entry_head(
                    entry,
                    url=entry_absolute_url(entry, collection) or "",
                    site=services_of(Settings).site_name(request.app),
                    author=entry.author_name if collection.show_author else "",
                    languages=languages,
                ),
                # The lists this page links show its language, so that they have this entry.
                "list_locale": entry.locale,
                **chrome,
                **assets,
                "builder_styles": assets["builder_styles"] or entry.is_visual,
                "entry": entry,
                "page_locale": entry.locale,
                "tags": tags,
                "body_html": body_html,
                "custom_fields": visible_fields(collection, entry.fields or {}, card_only=False),
                **({"preview": preview} if preview else {}),
                **({"enable_newsletter": False} if preview else {}),
            },
        )
    return response, types


def visible_fields(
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
        if spec.kind == "url":
            from karu_pages.richtext import safe_url

            val = safe_url(str(val))
            if not val:
                continue
        display = val
        if spec.kind == "select":
            option_map = dict(spec.options)
            chosen = option_map.get(str(val))
            display = _(chosen) if chosen else val
        elif spec.kind == "checkbox":
            display = _("Yes")
        rows.append(
            {
                "name": spec.name,
                "label": _(spec.label),
                "kind": spec.kind,
                "value": val,
                "display": display,
            }
        )
    return rows
