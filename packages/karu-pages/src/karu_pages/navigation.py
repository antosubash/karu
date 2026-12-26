"""Validation, URL resolution, and active-link highlighting for menus and site chrome."""

from __future__ import annotations

import html as html_lib
import re
import secrets
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import unquote

import sqlalchemy as sa
from karu import db
from karu.i18n import gettext as _
from markupsafe import Markup

from karu_pages.blocks import is_valid_slug, normalize_slug, safe_url
from karu_pages.models import Page, PageMenu
from karu_pages.urls import page_public_url

MAX_MENU_ITEMS = 50
MAX_MENU_CHILDREN = 25
CHROME_KINDS: tuple[str, str] = ("header", "footer")
CHROME_DEFAULT = "__default__"
CHROME_NONE = "__none__"

_ITEM_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_NAV_LINK_RE = re.compile(
    r'(<a class="(?:kp-nav-(?:sub)?link|kp-footer-link)"|<li><a) href="([^"]+)"(?!\s+aria-current=)'
)


class MenuValidationError(ValueError):
    """Raised when navigation menu items fail structural or URL validation."""

    def __init__(self, message: str, *, field: str = "items") -> None:
        super().__init__(message)
        self.field = field

    def payload(self) -> dict[str, str]:
        """Return a JSON error payload suitable for API responses."""
        return {"error": str(self), "field": self.field}


def new_menu_item_id() -> str:
    """Generate a short stable identifier for a navigation menu item."""
    return f"nav_{secrets.token_hex(4)}"


def parse_chrome_ref(raw: Any) -> str | None:  # noqa: ANN401
    """Normalize a page's header/footer choice: ``None`` = default, ``""`` = hidden, else slug."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(_("Choose a valid header or footer option."))
    cleaned = raw.strip()
    if cleaned == CHROME_DEFAULT:
        return None
    if cleaned in ("", CHROME_NONE):
        return ""
    slug = normalize_slug(cleaned)
    if not is_valid_slug(slug) or "/" in slug:
        raise ValueError(_("Choose a valid header or footer option."))
    return slug


def format_chrome_ref(value: str | None) -> str:
    """Convert a stored ``Page.header_slug`` / ``footer_slug`` into an HTML select value."""
    if value is None:
        return CHROME_DEFAULT
    if value == "":
        return CHROME_NONE
    return value


def validate_menu_items(raw: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    """Validate and normalize a 2-level navigation menu item tree."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise MenuValidationError(_("Menu items must be a JSON list."))
    if len(raw) > MAX_MENU_ITEMS:
        raise MenuValidationError(
            _("A menu can hold at most {limit} top-level items.").format(limit=MAX_MENU_ITEMS)
        )
    seen_ids: set[str] = set()
    return [
        _validate_one_item(entry, index=idx, depth=0, seen_ids=seen_ids)
        for idx, entry in enumerate(raw)
    ]


def _validate_one_item(
    raw: Any,  # noqa: ANN401
    *,
    index: int,
    depth: int,
    seen_ids: set[str],
) -> dict[str, Any]:
    prefix = f"items.{index}" if depth == 0 else f"children.{index}"
    if not isinstance(raw, Mapping):
        raise MenuValidationError(_("Each menu item must be an object."), field=prefix)

    raw_id = raw.get("id")
    item_id = (
        raw_id
        if isinstance(raw_id, str) and _ITEM_ID.fullmatch(raw_id) and raw_id not in seen_ids
        else new_menu_item_id()
    )
    seen_ids.add(item_id)

    raw_label = raw.get("label")
    label = raw_label.strip() if isinstance(raw_label, str) else ""
    if not label or len(label) > 120:
        raise MenuValidationError(
            _("Menu item label must be between 1 and 120 characters."),
            field=f"{prefix}.label",
        )

    raw_kind = str(raw.get("kind") or "url").strip().lower()
    if raw_kind not in ("url", "page"):
        raise MenuValidationError(
            _("Menu item type must be 'url' or 'page'."),
            field=f"{prefix}.kind",
        )

    url = ""
    page_slug = ""
    if raw_kind == "page":
        raw_slug = raw.get("page_slug")
        page_slug = normalize_slug(raw_slug) if isinstance(raw_slug, str) else ""
        if not is_valid_slug(page_slug):
            raise MenuValidationError(
                _("Pick a valid page slug for this menu item."),
                field=f"{prefix}.page_slug",
            )
    else:
        raw_url = raw.get("url")
        if raw_url is None:
            raw_url = ""
        if not isinstance(raw_url, str):
            raise MenuValidationError(_("Enter a valid link URL."), field=f"{prefix}.url")
        checked = safe_url(raw_url)
        if checked is None or len(checked) > 500:
            raise MenuValidationError(
                _("Enter a valid http(s), mailto, anchor, or relative URL."),
                field=f"{prefix}.url",
            )
        url = checked

    raw_target = str(raw.get("target") or "").strip()
    if raw_target not in ("", "_blank"):
        raise MenuValidationError(
            _("Menu item target must be empty or '_blank'."),
            field=f"{prefix}.target",
        )

    children: list[dict[str, Any]] = []
    raw_children = raw.get("children")
    if raw_children is not None:
        if not isinstance(raw_children, list):
            raise MenuValidationError(
                _("Menu item children must be a list."),
                field=f"{prefix}.children",
            )
        if depth >= 1 and raw_children:
            raise MenuValidationError(
                _("Menus support at most two levels of navigation."),
                field=f"{prefix}.children",
            )
        if len(raw_children) > MAX_MENU_CHILDREN:
            raise MenuValidationError(
                _("A dropdown can hold at most {limit} links.").format(limit=MAX_MENU_CHILDREN),
                field=f"{prefix}.children",
            )
        children = [
            _validate_one_item(child, index=c_idx, depth=depth + 1, seen_ids=seen_ids)
            for c_idx, child in enumerate(raw_children)
        ]

    if raw_kind == "url" and not url and not children:
        raise MenuValidationError(
            _("Enter a URL or add dropdown items to this menu entry."),
            field=f"{prefix}.url",
        )

    return {
        "id": item_id,
        "label": label,
        "kind": raw_kind,
        "url": url,
        "page_slug": page_slug,
        "target": raw_target,
        "children": children,
    }


def _collect_page_slugs(items: Sequence[Mapping[str, Any]]) -> set[str]:
    slugs: set[str] = set()
    for item in items:
        if item.get("kind") == "page" and isinstance(item.get("page_slug"), str):
            slug = normalize_slug(item["page_slug"])
            if slug:
                slugs.add(slug)
        children = item.get("children")
        if isinstance(children, list):
            slugs.update(_collect_page_slugs(children))
    return slugs


async def _load_referenced_pages(
    slugs: set[str],
    *,
    locale: str,
    default_locale: str,
    include_drafts: bool,
) -> dict[str, Page]:
    if not slugs:
        return {}
    locales = (locale,) if locale == default_locale else (locale, default_locale)
    base = sa.select(Page) if include_drafts else Page.published()
    stmt = base.where(Page.slug.in_(sorted(slugs)), Page.locale.in_(locales))
    async with db.session(read_only=True) as session:
        rows = list((await session.scalars(stmt)).all())
    resolved: dict[str, Page] = {}
    for row in rows:
        existing = resolved.get(row.slug)
        if existing is None or row.locale == locale:
            resolved[row.slug] = row
    return resolved


def _resolve_item(
    raw: Mapping[str, Any],
    pages_by_slug: Mapping[str, Page],
    *,
    include_drafts: bool,
) -> dict[str, Any] | None:
    raw_children = raw.get("children")
    resolved_children: list[dict[str, Any]] = []
    if isinstance(raw_children, list):
        for child in raw_children:
            if not isinstance(child, Mapping):
                continue
            item = _resolve_item(child, pages_by_slug, include_drafts=include_drafts)
            if item is not None:
                resolved_children.append(item)

    kind = str(raw.get("kind") or "url")
    label = str(raw.get("label") or "").strip()
    if not label:
        return None
    target = "_blank" if raw.get("target") == "_blank" else ""
    page_slug = ""
    is_draft = False
    href = ""

    if kind == "page":
        page_slug = normalize_slug(str(raw.get("page_slug") or ""))
        page = pages_by_slug.get(page_slug)
        if page is None:
            if include_drafts:
                is_draft = True
                href = "#"
            elif not resolved_children:
                return None
        else:
            is_draft = not page.is_published
            href = page_public_url(page) or "#"
    else:
        checked = safe_url(str(raw.get("url") or ""))
        if checked is None:
            return None
        href = checked
        if not href and not resolved_children:
            return None

    return {
        "id": str(raw.get("id") or ""),
        "label": label,
        "kind": kind,
        "href": href,
        "page_slug": page_slug,
        "target": target,
        "external": href.startswith(("http://", "https://")),
        "is_draft": is_draft,
        "children": resolved_children,
    }


async def resolve_menu_record(
    menu: PageMenu,
    *,
    locale: str,
    default_locale: str,
    include_drafts: bool = False,
) -> dict[str, Any]:
    """Resolve a ``PageMenu`` model into a cached, SSR-safe structured dict."""
    raw_items = menu.items if isinstance(menu.items, list) else []
    slugs = _collect_page_slugs(raw_items)
    pages_by_slug = await _load_referenced_pages(
        slugs,
        locale=locale,
        default_locale=default_locale,
        include_drafts=include_drafts,
    )
    items: list[dict[str, Any]] = []
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            continue
        item = _resolve_item(raw, pages_by_slug, include_drafts=include_drafts)
        if item is not None:
            items.append(item)
    return {
        "id": menu.id,
        "name": menu.name,
        "slug": menu.slug,
        "locale": menu.locale,
        "description": menu.description,
        "items": items,
    }


def _normalize_nav_target(raw: str | None) -> tuple[str, str]:
    """Return ``(normalized_path, query)`` for exact active-link matching."""
    if not raw:
        return "", ""
    unescaped = html_lib.unescape(raw).strip()
    no_frag = unescaped.split("#", 1)[0]
    if "?" in no_frag:
        path_part, query_part = no_frag.split("?", 1)
    else:
        path_part, query_part = no_frag, ""
    # A link's address is percent-encoded and the request's path is not.
    path_part = unicodedata.normalize("NFC", unquote(path_part.strip()))
    if path_part and path_part != "/":
        path_part = path_part.rstrip("/")
    return path_part, query_part.strip()


def normalize_nav_path(path: str | None) -> str:
    """Normalize a request path for active-link matching (stripping trailing slash except root)."""
    norm_path, _ = _normalize_nav_target(path)
    return norm_path


def mark_active_links(
    html: str | Markup,
    current_path: str | None,
    *,
    extra_paths: Sequence[str] = (),
) -> Markup:
    """Add ``aria-current="page"`` to matching nav links in a pre-rendered cached fragment."""
    targets = {
        pair
        for candidate in (current_path, *extra_paths)
        if (pair := _normalize_nav_target(candidate))[0]
    }
    text = str(html)
    if not targets or not text:
        return Markup(text)  # noqa: S704 - pre-rendered Jinja autoescaped chrome HTML

    def _replace(match: re.Match[str]) -> str:
        prefix, raw_href = match.group(1), match.group(2)
        if _normalize_nav_target(raw_href) in targets:
            return f'{prefix} href="{raw_href}" aria-current="page"'
        return match.group(0)

    return Markup(_NAV_LINK_RE.sub(_replace, text))  # noqa: S704 - targeted attribute pass


def collect_menu_slugs_from_blocks(blocks: Sequence[Any]) -> list[str]:
    """Recursively collect distinct normalized menu slugs referenced inside block props/slots."""
    found: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any) -> None:  # noqa: ANN401
        if isinstance(raw, str):
            slug = normalize_slug(raw)
            if slug and slug not in seen:
                seen.add(slug)
                found.append(slug)

    for block in blocks:
        if not isinstance(block, Mapping):
            continue
        props = block.get("props")
        if isinstance(props, Mapping):
            _add(props.get("menu_slug"))
            _add(props.get("bottom_menu_slug"))
            columns = props.get("columns")
            if isinstance(columns, list):
                for col in columns:
                    if isinstance(col, Mapping):
                        _add(col.get("menu_slug"))
        slots = block.get("slots")
        if isinstance(slots, Mapping):
            for children in slots.values():
                if isinstance(children, list):
                    for slug in collect_menu_slugs_from_blocks(children):
                        _add(slug)
    return found


def safe_brand_href(raw: str | None) -> str:
    """Return a safe brand link URL, defaulting to ``'/'``."""
    checked = safe_url(raw or "")
    return checked if checked else "/"


def brand_initial(name: str) -> str:
    """Return the uppercase initial glyph used as a fallback monogram."""
    stripped = name.strip()
    return stripped[:1].upper() if stripped else "K"
