"""Built-in Navigation components: ``navbar`` and ``footer``, backed by cached ``PageMenu`` data."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu import dates, require_app
from karu.i18n import gettext as _
from karu.i18n import gettext_noop
from markupsafe import Markup

from karu_pages.blocks import normalize_slug
from karu_pages.chrome import get_menu, include_draft_menus
from karu_pages.components import BlockContext, Component, Prop
from karu_pages.navigation import brand_initial, safe_brand_href


def _resolve_brand(props: Mapping[str, Any]) -> dict[str, Any] | None:
    mode = str(props.get("brand_mode") or "app")
    if mode == "hidden":
        return None
    app_brand = require_app("karu_pages").brand
    if mode == "custom":
        name = str(props.get("brand_name") or "").strip() or app_brand.name
        logo = str(props.get("logo_url") or "").strip() or None
        logo_dark = str(props.get("logo_dark_url") or "").strip() or None
        tagline = str(props.get("tagline") or "").strip()
    else:
        name = str(props.get("brand_name") or "").strip() or app_brand.name
        logo = str(props.get("logo_url") or "").strip() or app_brand.logo
        logo_dark = str(props.get("logo_dark_url") or "").strip() or app_brand.logo_dark
        tagline = str(props.get("tagline") or "").strip() or app_brand.tagline
    return {
        "name": name,
        "initial": brand_initial(name),
        "logo": logo,
        "logo_dark": logo_dark,
        "tagline": tagline,
        "href": safe_brand_href(str(props.get("brand_href") or "/")),
    }


def _active_render_locale() -> str | None:
    from karu_pages.renderer import _CURRENT_PAGE_LOCALE

    return _CURRENT_PAGE_LOCALE.get() or None


async def _render_navbar(ctx: BlockContext) -> Markup:
    locale = _active_render_locale()
    drafts = ctx.editing or include_draft_menus()
    menu_slug = normalize_slug(str(ctx.props.get("menu_slug") or ""))
    menu = await get_menu(menu_slug, locale=locale, include_drafts=drafts) if menu_slug else None
    brand = _resolve_brand(ctx.props)
    app = require_app("karu_pages")
    html = app.views.render(
        "pages::blocks/navbar",
        {
            "block_id": ctx.block_id,
            "props": ctx.props,
            "brand": brand,
            "menu": menu,
            "menu_slug": menu_slug,
            "items": menu["items"] if menu else [],
            "nav_label": (menu["name"] if menu else "") or _("Main navigation"),
            "editing": ctx.editing,
        },
    )
    return Markup(html)  # noqa: S704 - Jinja2 autoescaped template output


async def _render_footer(ctx: BlockContext) -> Markup:
    locale = _active_render_locale()
    drafts = ctx.editing or include_draft_menus()
    brand = _resolve_brand(ctx.props)

    raw_columns = ctx.props.get("columns")
    columns: list[dict[str, Any]] = []
    if isinstance(raw_columns, list):
        for col in raw_columns:
            if not isinstance(col, Mapping):
                continue
            slug = normalize_slug(str(col.get("menu_slug") or ""))
            heading = str(col.get("heading") or "").strip()
            if not slug:
                continue
            menu = await get_menu(slug, locale=locale, include_drafts=drafts)
            if menu is None and not ctx.editing:
                continue
            columns.append(
                {
                    "slug": slug,
                    "heading": heading or (menu["name"] if menu else slug),
                    "links": menu["items"] if menu else [],
                    "missing": menu is None,
                }
            )

    bottom_slug = normalize_slug(str(ctx.props.get("bottom_menu_slug") or ""))
    bottom_menu = (
        await get_menu(bottom_slug, locale=locale, include_drafts=drafts) if bottom_slug else None
    )

    raw_social = ctx.props.get("social_links")
    social_links: list[dict[str, str]] = []
    if isinstance(raw_social, list):
        for entry in raw_social:
            if not isinstance(entry, Mapping):
                continue
            label = str(entry.get("label") or "").strip()
            url = str(entry.get("url") or "").strip()
            if label and url:
                social_links.append({"label": label, "url": url})

    raw_copy = str(ctx.props.get("copyright") or "").strip()
    brand_name = brand["name"] if brand else require_app("karu_pages").brand.name
    copyright_text = raw_copy.replace("{year}", str(dates.now().year)).replace(
        "{brand}", brand_name
    )

    app = require_app("karu_pages")
    html = app.views.render(
        "pages::blocks/footer",
        {
            "block_id": ctx.block_id,
            "props": ctx.props,
            "brand": brand,
            "columns": columns,
            "bottom_menu": bottom_menu,
            "bottom_slug": bottom_slug,
            "bottom_items": bottom_menu["items"] if bottom_menu else [],
            "social_links": social_links,
            "copyright_text": copyright_text,
            "editing": ctx.editing,
        },
    )
    return Markup(html)  # noqa: S704 - Jinja2 autoescaped template output


def chrome_components() -> tuple[Component, ...]:
    """Return built-in ``navbar``, ``footer`` and ``languages`` components."""
    return (
        Component(
            type="languages",
            label=gettext_noop("Language links"),
            category=gettext_noop("Navigation"),
            icon="languages",
            description=gettext_noop(
                "Links to the same page in its other languages. Shows once a second one is "
                "published."
            ),
            template="pages::blocks/languages",
        ),
        Component(
            type="navbar",
            label=gettext_noop("Navigation bar"),
            category=gettext_noop("Navigation"),
            icon="navbar",
            description=gettext_noop(
                "Responsive header bar with brand logo, menu links, dropdowns, and action buttons."
            ),
            props=(
                Prop(
                    name="menu_slug",
                    label=gettext_noop("Menu slug"),
                    kind="text",
                    default="main",
                    placeholder="main",
                    translate=False,
                ),
                Prop(
                    name="brand_mode",
                    label=gettext_noop("Brand"),
                    kind="select",
                    default="app",
                    options=(
                        ("app", gettext_noop("App brand")),
                        ("custom", gettext_noop("Custom")),
                        ("hidden", gettext_noop("Hidden")),
                    ),
                ),
                Prop(
                    name="brand_name",
                    label=gettext_noop("Brand name override"),
                    kind="text",
                    default="",
                    placeholder=gettext_noop("Leave blank to use app brand"),
                ),
                Prop(name="logo_url", label=gettext_noop("Logo image"), kind="image", default=""),
                Prop(
                    name="logo_dark_url",
                    label=gettext_noop("Dark logo image"),
                    kind="image",
                    default="",
                ),
                Prop(name="brand_href", label=gettext_noop("Brand link"), kind="url", default="/"),
                Prop(
                    name="cta_label",
                    label=gettext_noop("Primary button"),
                    kind="text",
                    default="",
                ),
                Prop(
                    name="cta_url", label=gettext_noop("Primary button URL"), kind="url", default=""
                ),
                Prop(
                    name="secondary_label",
                    label=gettext_noop("Secondary button"),
                    kind="text",
                    default="",
                ),
                Prop(
                    name="secondary_url",
                    label=gettext_noop("Secondary button URL"),
                    kind="url",
                    default="",
                ),
                Prop(
                    name="layout",
                    label=gettext_noop("Layout"),
                    kind="select",
                    default="split",
                    options=(
                        ("split", gettext_noop("Split")),
                        ("centered", gettext_noop("Centered")),
                        ("minimal", gettext_noop("Minimal")),
                    ),
                ),
                Prop(
                    name="theme",
                    label=gettext_noop("Theme"),
                    kind="select",
                    default="default",
                    options=(
                        ("default", gettext_noop("Default")),
                        ("muted", gettext_noop("Muted")),
                        ("dark", gettext_noop("Dark")),
                    ),
                ),
                Prop(
                    name="sticky",
                    label=gettext_noop("Stick to top on scroll"),
                    kind="boolean",
                    default=False,
                ),
            ),
            render=_render_navbar,
        ),
        Component(
            type="footer",
            label=gettext_noop("Site footer"),
            category=gettext_noop("Navigation"),
            icon="footer",
            description=gettext_noop(
                "Multi-column footer with brand summary, menu navbars, social links, and copyright."
            ),
            props=(
                Prop(
                    name="brand_mode",
                    label=gettext_noop("Brand"),
                    kind="select",
                    default="app",
                    options=(
                        ("app", gettext_noop("App brand")),
                        ("custom", gettext_noop("Custom")),
                        ("hidden", gettext_noop("Hidden")),
                    ),
                ),
                Prop(
                    name="brand_name",
                    label=gettext_noop("Brand name override"),
                    kind="text",
                    default="",
                    placeholder=gettext_noop("Leave blank to use app brand"),
                ),
                Prop(
                    name="tagline",
                    label=gettext_noop("Tagline"),
                    kind="textarea",
                    default="",
                    placeholder=gettext_noop("Leave blank to use app brand tagline"),
                ),
                Prop(name="logo_url", label=gettext_noop("Logo image"), kind="image", default=""),
                Prop(
                    name="logo_dark_url",
                    label=gettext_noop("Dark logo image"),
                    kind="image",
                    default="",
                ),
                Prop(name="brand_href", label=gettext_noop("Brand link"), kind="url", default="/"),
                Prop(
                    name="columns",
                    label=gettext_noop("Footer menus"),
                    kind="items",
                    default=(),
                    item_fields=(
                        Prop(
                            name="menu_slug",
                            label=gettext_noop("Menu slug"),
                            kind="text",
                            default="",
                            placeholder="footer-product",
                        ),
                        Prop(
                            name="heading",
                            label=gettext_noop("Heading override"),
                            kind="text",
                            default="",
                            placeholder=gettext_noop("Uses menu name by default"),
                        ),
                    ),
                ),
                Prop(
                    name="bottom_menu_slug",
                    label=gettext_noop("Bottom legal menu slug"),
                    kind="text",
                    default="",
                    placeholder="footer-legal",
                ),
                Prop(
                    name="social_links",
                    label=gettext_noop("Social links"),
                    kind="items",
                    default=(),
                    item_fields=(
                        Prop(name="label", label=gettext_noop("Label"), default="GitHub"),
                        Prop(name="url", label=gettext_noop("URL"), kind="url", default=""),
                    ),
                ),
                Prop(
                    name="copyright",
                    label=gettext_noop("Copyright"),
                    kind="text",
                    default="© {year} {brand}.",
                ),
                Prop(
                    name="theme",
                    label=gettext_noop("Theme"),
                    kind="select",
                    default="muted",
                    options=(
                        ("muted", gettext_noop("Muted")),
                        ("default", gettext_noop("Default")),
                        ("dark", gettext_noop("Dark")),
                    ),
                ),
            ),
            render=_render_footer,
        ),
    )
