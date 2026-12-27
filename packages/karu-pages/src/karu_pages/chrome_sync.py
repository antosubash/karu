"""Export, validation, and transactional import helpers for menus and header/footer chrome."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from karu_pages.blocks import (
    BlockValidationError,
    is_valid_locale,
    is_valid_slug,
    normalize_locale,
    normalize_slug,
    validate_blocks,
)
from karu_pages.components import ComponentRegistry
from karu_pages.models import PageMenu, SiteChrome
from karu_pages.navigation import (
    CHROME_KINDS,
    MenuValidationError,
    collect_menu_slugs_from_blocks,
    parse_chrome_ref,
    validate_menu_items,
)

MAX_IMPORT_MENUS = 200
MAX_IMPORT_CHROME = 200


def serialize_menu(menu: PageMenu) -> dict[str, Any]:
    """Serialize one ``PageMenu`` to its portable JSON-bundle form."""
    return {
        "slug": menu.slug,
        "locale": menu.locale,
        "name": menu.name,
        "description": menu.description,
        "items": menu.items or [],
    }


def serialize_chrome(item: SiteChrome) -> dict[str, Any]:
    """Serialize one ``SiteChrome`` header or footer to its portable JSON-bundle form."""
    return {
        "kind": item.kind,
        "slug": item.slug,
        "locale": item.locale,
        "name": item.name,
        "description": item.description,
        "is_default": item.is_default,
        "blocks": item.blocks or [],
    }


async def export_chrome_for_pages(
    session: AsyncSession,
    *,
    pages: Sequence[Mapping[str, Any]] | None,
    default_locale: str,
) -> list[dict[str, Any]]:
    """Export all (or page-referenced, with locale fallback) site headers and footers."""
    chrome_rows = list(
        (
            await session.scalars(
                sa.select(SiteChrome).order_by(
                    SiteChrome.kind.asc(),
                    SiteChrome.locale.asc(),
                    SiteChrome.slug.asc(),
                    SiteChrome.id.asc(),
                )
            )
        ).all()
    )
    if pages is None:
        return [serialize_chrome(c) for c in chrome_rows]

    by_key = {(c.kind, c.locale, c.slug): c for c in chrome_rows}
    defaults_by_key: dict[tuple[str, str], SiteChrome] = {}
    for c in chrome_rows:
        if c.is_default:
            defaults_by_key.setdefault((c.kind, c.locale), c)

    selected_ids: set[int] = set()
    for p in pages:
        loc = str(p["locale"])
        for kind, field in (("header", "header_slug"), ("footer", "footer_slug")):
            ref = p.get(field)
            if ref == "":
                continue
            chosen: SiteChrome | None = None
            if ref is None:
                chosen = defaults_by_key.get((kind, loc)) or defaults_by_key.get(
                    (kind, default_locale)
                )
            elif isinstance(ref, str) and ref:
                chosen = by_key.get((kind, loc, ref)) or by_key.get((kind, default_locale, ref))
            if chosen is not None:
                selected_ids.add(chosen.id)

    return [serialize_chrome(c) for c in chrome_rows if c.id in selected_ids]


async def export_menus_for_blocks(
    session: AsyncSession,
    *,
    blocks: Sequence[Any] | None,
    locales: set[str],
    default_locale: str,
) -> list[dict[str, Any]]:
    """Export all (or block-referenced, with locale fallback) navigation menus."""
    menu_rows = list(
        (
            await session.scalars(
                sa.select(PageMenu).order_by(
                    PageMenu.locale.asc(), PageMenu.slug.asc(), PageMenu.id.asc()
                )
            )
        ).all()
    )
    if blocks is None:
        return [serialize_menu(m) for m in menu_rows]

    menu_slugs = set(collect_menu_slugs_from_blocks(blocks))
    if not menu_slugs:
        return []
    by_loc_slug = {(m.locale, m.slug): m for m in menu_rows}
    selected_ids: set[int] = set()
    for slug in menu_slugs:
        for loc in locales:
            chosen = by_loc_slug.get((loc, slug)) or by_loc_slug.get((default_locale, slug))
            if chosen is not None:
                selected_ids.add(chosen.id)
    return [serialize_menu(m) for m in menu_rows if m.id in selected_ids]


def parse_page_chrome_refs(
    entry: Mapping[str, Any],
    *,
    label: str,
    slug: str,
    errors: list[str],
) -> tuple[dict[str, Any], bool]:
    """Validate optional ``header_slug`` and ``footer_slug`` fields on one bundle page entry."""
    parsed: dict[str, Any] = {}
    ok = True
    for field in ("header_slug", "footer_slug"):
        if field not in entry:
            parsed[f"{field}_set"] = False
            parsed[field] = None
            continue
        try:
            parsed[field] = parse_chrome_ref(entry.get(field))
            parsed[f"{field}_set"] = True
        except ValueError:
            errors.append(f"{label} ({slug}): invalid {field} {entry.get(field)!r}.")
            ok = False
    return parsed, ok


def parse_bundle_chrome(
    data: Mapping[str, Any],
    registry: ComponentRegistry,
    *,
    default_locale: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Validate optional ``menus`` and ``chrome`` lists in a bundle."""
    errors: list[str] = []
    menus = _parse_menus(data.get("menus"), default_locale=default_locale, errors=errors)
    chrome = _parse_chrome(
        data.get("chrome"), registry, default_locale=default_locale, errors=errors
    )
    return menus, chrome, errors


def _parse_menus(
    raw: Any,  # noqa: ANN401
    *,
    default_locale: str,
    errors: list[str],
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append("Bundle 'menus' must be a list of menu objects.")
        return []
    if len(raw) > MAX_IMPORT_MENUS:
        errors.append(f"A bundle can contain at most {MAX_IMPORT_MENUS} menus.")
        return []
    seen: set[tuple[str, str]] = set()
    parsed: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw):
        label = f"menus[{idx}]"
        if not isinstance(entry, Mapping):
            errors.append(f"{label}: menu entry must be a JSON object.")
            continue
        slug = normalize_slug(str(entry.get("slug") or ""))
        if not is_valid_slug(slug) or "/" in slug:
            errors.append(f"{label}: invalid menu slug {entry.get('slug')!r}.")
            continue
        loc = normalize_locale(
            str(entry.get("locale")) if entry.get("locale") is not None else None,
            default=default_locale,
        )
        if not is_valid_locale(loc):
            errors.append(f"{label} ({slug}): invalid locale {entry.get('locale')!r}.")
            continue
        if (loc, slug) in seen:
            errors.append(f"{label}: duplicate menu ({loc}, {slug}).")
            continue
        seen.add((loc, slug))
        name = str(entry.get("name") or "").strip()
        if not name or len(name) > 160:
            errors.append(f"{label} ({slug}): name must be between 1 and 160 characters.")
            continue
        desc = str(entry.get("description") or "").strip()[:500]
        try:
            items = validate_menu_items(entry.get("items") or [])
        except MenuValidationError as exc:
            errors.append(f"{label} ({slug}): {exc}")
            continue
        parsed.append(
            {"slug": slug, "locale": loc, "name": name, "description": desc, "items": items}
        )
    return parsed


def _parse_chrome(
    raw: Any,  # noqa: ANN401
    registry: ComponentRegistry,
    *,
    default_locale: str,
    errors: list[str],
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append("Bundle 'chrome' must be a list of header/footer objects.")
        return []
    if len(raw) > MAX_IMPORT_CHROME:
        errors.append(f"A bundle can contain at most {MAX_IMPORT_CHROME} header/footer entries.")
        return []
    seen: set[tuple[str, str, str]] = set()
    default_seen: set[tuple[str, str]] = set()
    parsed: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw):
        label = f"chrome[{idx}]"
        if not isinstance(entry, Mapping):
            errors.append(f"{label}: chrome entry must be a JSON object.")
            continue
        kind = str(entry.get("kind") or "").strip().lower()
        if kind not in CHROME_KINDS:
            errors.append(f"{label}: kind must be 'header' or 'footer'.")
            continue
        slug = normalize_slug(str(entry.get("slug") or ""))
        if not is_valid_slug(slug) or "/" in slug:
            errors.append(f"{label}: invalid slug {entry.get('slug')!r}.")
            continue
        loc = normalize_locale(
            str(entry.get("locale")) if entry.get("locale") is not None else None,
            default=default_locale,
        )
        if not is_valid_locale(loc):
            errors.append(f"{label} ({slug}): invalid locale {entry.get('locale')!r}.")
            continue
        key = (loc, kind, slug)
        if key in seen:
            errors.append(f"{label}: duplicate {kind} ({loc}, {slug}).")
            continue
        seen.add(key)
        is_default = bool(entry.get("is_default", False))
        if is_default:
            if (loc, kind) in default_seen:
                errors.append(f"{label} ({slug}): multiple default {kind} entries for '{loc}'.")
                continue
            default_seen.add((loc, kind))
        name = str(entry.get("name") or "").strip()
        if not name or len(name) > 160:
            errors.append(f"{label} ({slug}): name must be between 1 and 160 characters.")
            continue
        desc = str(entry.get("description") or "").strip()[:500]
        try:
            blocks = validate_blocks(entry.get("blocks", []), registry)
        except BlockValidationError as exc:
            errors.append(f"{label} ({slug}): {exc}")
            continue
        parsed.append(
            {
                "kind": kind,
                "slug": slug,
                "locale": loc,
                "name": name,
                "description": desc,
                "is_default": is_default,
                "blocks": blocks,
            }
        )
    return parsed


def _writes_chrome(
    entry: Mapping[str, Any], existing: SiteChrome | None, *, mode: str, status_policy: str
) -> bool:
    """Return whether an import creates or changes the header or footer of ``entry``."""
    if existing is None:
        # Default chrome shows on every live page immediately, so skip under draft imports.
        return mode != "update_only" and not (status_policy == "draft" and entry["is_default"])
    return (
        mode != "create_only"
        and status_policy != "draft"
        and (
            existing.name != entry["name"]
            or existing.description != entry["description"]
            or existing.is_default != entry["is_default"]
            or (existing.blocks or []) != entry["blocks"]
        )
    )


def _writes_menu(entry: Mapping[str, Any], existing: PageMenu | None, *, mode: str) -> bool:
    """Return whether an import that publishes creates or changes the menu of ``entry``."""
    if existing is None:
        return mode != "update_only"
    return mode != "create_only" and (
        existing.name != entry["name"]
        or existing.description != entry["description"]
        or (existing.items or []) != entry["items"]
    )


async def _menus_here(session: AsyncSession) -> dict[tuple[str, str], PageMenu]:
    return {(m.locale, m.slug): m for m in (await session.scalars(sa.select(PageMenu))).all()}


def _menus_to_write(
    menus: Sequence[dict[str, Any]],
    existing: Mapping[tuple[str, str], PageMenu],
    *,
    mode: str,
    status_policy: str,
) -> list[dict[str, Any]]:
    # A menu has no draft, so an import as drafts leaves them all alone.
    if status_policy == "draft":
        return []
    return [
        entry
        for entry in menus
        if _writes_menu(entry, existing.get((entry["locale"], entry["slug"])), mode=mode)
    ]


async def menus_to_write(
    session: AsyncSession,
    menus: Sequence[dict[str, Any]],
    *,
    mode: str,
    status_policy: str,
) -> list[dict[str, Any]]:
    """Return the menus that an import would write, without writing them."""
    if not menus:
        return []
    existing = await _menus_here(session)
    return _menus_to_write(menus, existing, mode=mode, status_policy=status_policy)


async def chrome_to_write(
    session: AsyncSession,
    chrome: Sequence[dict[str, Any]],
    *,
    mode: str,
    status_policy: str,
) -> list[dict[str, Any]]:
    """Return the headers and footers that an import would write, without writing them."""
    if not chrome:
        return []
    rows = (await session.scalars(sa.select(SiteChrome))).all()
    existing = {(c.locale, c.kind, c.slug): c for c in rows}
    return [
        entry
        for entry in chrome
        if _writes_chrome(
            entry,
            existing.get((entry["locale"], entry["kind"], entry["slug"])),
            mode=mode,
            status_policy=status_policy,
        )
    ]


async def apply_bundle_chrome(
    session: AsyncSession,
    menus: list[dict[str, Any]],
    chrome: list[dict[str, Any]],
    *,
    mode: str,
    status_policy: str,
    actor_id: str | None,
    written: list[dict[str, Any]],
    saved: list[tuple[PageMenu | SiteChrome, str]],
) -> None:
    """Import validated menus and header/footer chrome inside an active transaction.

    ``written`` gets the entries that are created or changed, and ``saved`` their rows, each
    with what happened to it.
    """
    existing_menus = await _menus_here(session) if menus else {}
    for entry in _menus_to_write(menus, existing_menus, mode=mode, status_policy=status_policy):
        written.append(entry)
        menu = existing_menus.get((entry["locale"], entry["slug"]))
        if menu is None:
            menu = PageMenu(
                name=entry["name"],
                slug=entry["slug"],
                locale=entry["locale"],
                description=entry["description"],
                items=entry["items"],
                author_id=actor_id,
            )
            session.add(menu)
            saved.append((menu, "created"))
        else:
            menu.name = entry["name"]
            menu.description = entry["description"]
            menu.items = entry["items"]
            saved.append((menu, "updated"))

    if chrome:
        all_chrome = list((await session.scalars(sa.select(SiteChrome))).all())
        existing_chrome = {(c.locale, c.kind, c.slug): c for c in all_chrome}
        existing_defaults = {(c.locale, c.kind) for c in all_chrome if c.is_default}
        for entry in chrome:
            existing = existing_chrome.get((entry["locale"], entry["kind"], entry["slug"]))
            if not _writes_chrome(entry, existing, mode=mode, status_policy=status_policy):
                continue
            written.append(entry)
            if existing is None:
                slot = (entry["locale"], entry["kind"])
                grant_default = bool(entry["is_default"])
                if grant_default and mode == "create_only" and slot in existing_defaults:
                    # create_only never mutates existing rows or steals the live default.
                    grant_default = False
                if grant_default:
                    await session.execute(
                        sa.update(SiteChrome)
                        .where(
                            SiteChrome.locale == entry["locale"],
                            SiteChrome.kind == entry["kind"],
                        )
                        .values(is_default=False)
                    )
                    existing_defaults.add(slot)
                region = SiteChrome(
                    kind=entry["kind"],
                    name=entry["name"],
                    slug=entry["slug"],
                    locale=entry["locale"],
                    description=entry["description"],
                    is_default=grant_default,
                    blocks=entry["blocks"],
                    author_id=actor_id,
                )
                session.add(region)
                saved.append((region, "created"))
                if grant_default:
                    await session.flush()
            else:
                if entry["is_default"] and not existing.is_default:
                    await session.execute(
                        sa.update(SiteChrome)
                        .where(
                            SiteChrome.locale == entry["locale"],
                            SiteChrome.kind == entry["kind"],
                            SiteChrome.id != existing.id,
                        )
                        .values(is_default=False)
                    )
                    existing_defaults.add((entry["locale"], entry["kind"]))
                existing.name = entry["name"]
                existing.description = entry["description"]
                existing.is_default = entry["is_default"]
                existing.blocks = entry["blocks"]
                saved.append((existing, "updated"))
