"""Portable JSON export and transactional import for syncing pages across environments."""

from __future__ import annotations

import copy
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from functools import partial
from typing import Any

import sqlalchemy as sa
from karu import dates, db, services_of
from karu.db import UniqueViolationError

from karu_pages.blocks import normalize_slug
from karu_pages.bundle import (
    BUNDLE_FORMAT,
    BUNDLE_VERSION,
    MAX_IMPORT_BYTES,
    MAX_IMPORT_PAGES,
    BundleError,
    SiteBundle,
    dumps_bundle,
    parse_bundle,
    parse_site,
    wrap_bundle,
)
from karu_pages.bundle_media import (
    add_media,
    export_media,
    find_existing,
    named_in,
    rewriter,
)
from karu_pages.bundle_report import ImportReport, PageDiff
from karu_pages.bundle_sections import sections_used, sync_sections
from karu_pages.caching import bump_cache_generation
from karu_pages.chrome_sync import (
    apply_bundle_chrome,
    chrome_to_write,
    export_chrome_for_pages,
    export_menus_for_blocks,
)
from karu_pages.components import ComponentRegistry
from karu_pages.events import PagesImported, SyncedBlockSaved, emit
from karu_pages.models import Page, SyncedBlock
from karu_pages.redirects import clear_redirect_for_slug
from karu_pages.settings import Settings
from karu_pages.snapshots import new_batch_id, prune_snapshots_for_pages, record_snapshot

__all__ = [
    "BUNDLE_FORMAT",
    "BUNDLE_VERSION",
    "IMPORT_MODES",
    "MAX_IMPORT_BYTES",
    "MAX_IMPORT_PAGES",
    "STATUS_POLICIES",
    "BundleError",
    "ImportReport",
    "PageDiff",
    "dumps_bundle",
    "export_bundle",
    "import_bundle",
    "parse_bundle",
    "serialize_page",
]

IMPORT_MODES = ("upsert", "create_only", "update_only")
STATUS_POLICIES = ("preserve", "draft")


def serialize_page(page: Page, *, live: bool = False) -> dict[str, Any]:
    """Serialize one page to its portable, environment-independent dict form.

    With ``live``, a published page is written as visitors see it, without later edits.
    """
    live = live and page.is_published
    return {
        "slug": page.slug,
        "locale": page.locale,
        "title": page.live_title if live else page.title,
        "description": page.live_description if live else page.description,
        "og_image": page.live_og_image if live else page.og_image,
        "canonical_url": page.canonical_url,
        "noindex": page.noindex,
        "is_homepage": page.is_homepage,
        "header_slug": page.header_slug,
        "footer_slug": page.footer_slug,
        "status": page.status,
        "published_at": page.published_at.isoformat() if page.published_at else None,
        "blocks": page.live_blocks if live else page.blocks or [],
    }


async def export_bundle(
    *,
    slugs: Sequence[str] | None = None,
    page_id: int | None = None,
    published_only: bool = False,
) -> dict[str, Any]:
    """Export selected (or all) pages into a deterministic bundle, with what they show.

    Their images, menus, headers/footers, and synced sections are included. Without a selection,
    everything is exported. Redirects, form messages, snapshots and schedules stay behind.
    ``missing_media`` lists addresses whose image is gone.
    """
    stmt = sa.select(Page).order_by(Page.locale.asc(), Page.slug.asc(), Page.id.asc())
    if page_id is not None:
        stmt = stmt.where(Page.id == page_id)
    if slugs:
        normalized = [normalize_slug(s) for s in slugs if s.strip()]
        if not normalized:
            return wrap_bundle([])
        stmt = stmt.where(Page.slug.in_(normalized))
    if published_only:
        stmt = stmt.where(Page.status == "published")

    everything = page_id is None and not slugs and not published_only
    default_locale = services_of(Settings).default_locale
    async with db.session(read_only=True) as session:
        rows = (await session.scalars(stmt)).all()
        pages = [serialize_page(page, live=published_only) for page in rows]
        all_sections = (
            await session.scalars(sa.select(SyncedBlock).order_by(SyncedBlock.slug))
        ).all()
        chrome = await export_chrome_for_pages(
            session,
            pages=None if everything else pages,
            default_locale=default_locale,
        )
        sections = all_sections if everything else sections_used([*pages, *chrome], all_sections)
        synced = [
            {
                "slug": item.slug,
                "name": item.name,
                "description": item.description,
                "blocks": item.blocks or [],
            }
            for item in sections
        ]
        all_blocks = (
            None
            if everything
            else [
                *(b for p in pages for b in (p.get("blocks") or [])),
                *(b for c in chrome for b in (c.get("blocks") or [])),
                *(b for s in synced for b in (s.get("blocks") or [])),
            ]
        )
        page_locales = {str(p["locale"]) for p in pages} or {default_locale}
        menus = await export_menus_for_blocks(
            session,
            blocks=all_blocks,
            locales=page_locales,
            default_locale=default_locale,
        )
    media, missing = await export_media([pages, synced, chrome])
    bundle = wrap_bundle(pages, synced, media, menus=menus, chrome=chrome)
    if missing:
        bundle["missing_media"] = missing
    return bundle


async def import_bundle(
    raw: str | bytes | Mapping[str, Any],
    *,
    mode: str = "upsert",
    status_policy: str = "preserve",
    dry_run: bool = False,
    note: str = "",
    actor_id: str | None = None,
    registry: ComponentRegistry | None = None,
) -> ImportReport:
    """Import pages from a bundle with dry-run diffing and automatic pre-import snapshots."""
    if mode not in IMPORT_MODES:
        raise BundleError(f"Unknown import mode {mode!r}. Expected one of {IMPORT_MODES}.")
    if status_policy not in STATUS_POLICIES:
        raise BundleError(
            f"Unknown status policy {status_policy!r}. Expected one of {STATUS_POLICIES}."
        )

    settings = services_of(Settings)
    active_registry = registry if registry is not None else settings.registry
    site = parse_site(raw, active_registry, default_locale=settings.default_locale)
    addresses, new_media = await find_existing(site.media)
    reused = len(site.media) - len(new_media)

    # Until an image is stored, its stand-in takes the place of the addresses it had: no
    # stored content holds one, so a plan shows the change.
    stand_ins = [f"new-image:{number}" for number in range(len(new_media))]
    for stand_in, item in zip(stand_ins, new_media, strict=True):
        addresses.update(dict.fromkeys(item.urls, stand_in))
    write = partial(
        _write_site,
        mode=mode,
        status_policy=status_policy,
        note=note.strip() or "Auto-snapshot before import",
        actor_id=actor_id,
    )
    used: set[str] = set()
    if dry_run or new_media:
        # Plan first: an image of an entry that an import skips is never stored.
        db.current().use_writer()  # a replica that lags would plan another import
        report, content = await write(_with_addresses(site, addresses), dry_run=True)
        used = named_in(content, stand_ins)
    if dry_run:
        return replace(report, media_added=len(used), media_reused=reused)

    # A stored image stays, also if the write fails: another import or an editor may use it
    # by then, and the next import of this bundle does.
    needed = [item for name, item in zip(stand_ins, new_media, strict=True) if name in used]
    addresses.update(await add_media(needed, author_id=actor_id))
    chrome_changed: list[bool] = []
    saved_sections: list[tuple[SyncedBlock, str]] = []
    report, _ = await write(
        _with_addresses(site, addresses),
        dry_run=False,
        unstored=set(stand_ins) - used,
        on_chrome_changed=lambda: chrome_changed.append(True),
        saved_sections=saved_sections,
    )
    await _announce(
        report,
        sections=saved_sections,
        actor_id=actor_id,
        chrome_changed=bool(chrome_changed),
    )
    return replace(report, media_added=len(used), media_reused=reused)


async def _announce(
    report: ImportReport,
    *,
    sections: Sequence[tuple[SyncedBlock, str]],
    actor_id: str | None,
    chrome_changed: bool,
) -> None:
    """Drop cached pages and tell listeners, once an import is saved."""
    if (
        report.created
        or report.updated
        or report.synced_created
        or report.synced_updated
        or chrome_changed
    ):
        await bump_cache_generation()
        for section, action in sections:
            await emit(SyncedBlockSaved(section.id, section.slug, action, actor_id=actor_id))
        await emit(
            PagesImported(
                created=report.created,
                updated=report.updated,
                skipped=report.skipped,
                batch_id=report.batch_id,
                actor_id=actor_id,
            )
        )


def _with_addresses(site: SiteBundle, addresses: Mapping[str, str]) -> SiteBundle:
    """Return ``site`` with its images named as they are here."""
    rewrite = rewriter(addresses)
    return SiteBundle(
        pages=[
            {
                **page,
                "blocks": rewrite(page["blocks"]),
                "og_image": rewrite(page["og_image"]),
                "canonical_url": rewrite(page["canonical_url"]),
            }
            for page in site.pages
        ],
        synced_blocks=[{**item, "blocks": rewrite(item["blocks"])} for item in site.synced_blocks],
        media=site.media,
        menus=site.menus,
        chrome=[{**item, "blocks": rewrite(item["blocks"])} for item in site.chrome],
    )


async def _write_site(
    site: SiteBundle,
    *,
    mode: str,
    status_policy: str,
    dry_run: bool,
    note: str,
    actor_id: str | None,
    unstored: Collection[str] = (),
    on_chrome_changed: Callable[[], None] | None = None,
    saved_sections: list[tuple[SyncedBlock, str]] | None = None,
) -> tuple[ImportReport, list[Any]]:
    """Plan the import of ``site`` and, unless ``dry_run``, apply it in one transaction.

    Returns the report and the entries of the bundle that are written. None of them may name
    an image in ``unstored``, which the plan left out.
    """
    settings = services_of(Settings)
    entries = site.pages
    slugs = [entry["slug"] for entry in entries]
    batch = new_batch_id("imp")
    if dry_run:
        async with db.session(read_only=True) as session:
            entries, takeovers = await _homepage_claims(
                session, entries, mode=mode, status_policy=status_policy
            )
            report = _plan_report(
                entries,
                await _load_existing_by_key(session, slugs),
                mode=mode,
                status_policy=status_policy,
                dry_run=True,
                batch_id=None,
                snapshots_created=0,
            )
            report = await sync_sections(
                session,
                site.synced_blocks,
                report,
                mode=mode,
                status_policy=status_policy,
                batch=batch,
                actor_id=actor_id,
            )
            chrome = await chrome_to_write(
                session, site.chrome, mode=mode, status_policy=status_policy
            )
            content = _written(entries, site.synced_blocks, chrome, report)
            return _with_takeovers(report, entries, takeovers), content

    now = dates.now()
    try:
        async with db.session() as session:
            entries, takeovers = await _homepage_claims(
                session, entries, mode=mode, status_policy=status_policy
            )
            existing_by_key = await _load_existing_by_key(session, slugs)
            planned = _plan_report(
                entries,
                existing_by_key,
                mode=mode,
                status_policy=status_policy,
                dry_run=False,
                batch_id=None,
                snapshots_created=0,
            )
            batch_id = batch if planned.updated else None
            snapshots_created = 0
            snapshotted_page_ids: list[int] = []

            for entry, diff in zip(entries, planned.diffs, strict=True):
                if diff.action not in ("create", "update"):
                    continue
                key = (entry["locale"], entry["slug"])
                existing = existing_by_key.get(key)
                target_status = _effective_status(entry["status"], status_policy)
                if existing is not None:
                    snapshot = await record_snapshot(
                        session,
                        existing,
                        reason="before_import",
                        note=note,
                        batch_id=batch_id,
                        author_id=actor_id,
                        max_snapshots=settings.max_snapshots_per_page,
                        flush=False,
                        prune=False,
                    )
                    if existing.has_unpublished_changes and _same_content(existing, entry):
                        # The import carries the draft on, so keep what visitors see instead.
                        snapshot.title = existing.live_title
                        snapshot.description = existing.live_description
                        snapshot.og_image = existing.live_og_image
                        snapshot.blocks = copy.deepcopy(existing.live_blocks)
                        snapshot.published_title = snapshot.published_blocks = None
                        snapshot.published_description = snapshot.published_og_image = None
                    snapshots_created += 1
                    snapshotted_page_ids.append(existing.id)
                page = existing or Page(
                    title=entry["title"],
                    slug=entry["slug"],
                    locale=entry["locale"],
                    author_id=actor_id,
                )
                published_at = _effective_published_at(
                    target_status, entry["published_at"], existing, now=now
                )
                _apply(page, entry, target_status, published_at)
                if existing is None:
                    session.add(page)
                    await clear_redirect_for_slug(
                        session, locale=entry["locale"], slug=entry["slug"]
                    )
                else:
                    page.version = (page.version or 1) + 1
                if key in takeovers:
                    await session.flush()
                    await session.execute(
                        sa.update(Page)
                        .where(Page.locale == page.locale, Page.id != page.id)
                        .values(is_homepage=False)
                    )

            planned = await sync_sections(
                session,
                site.synced_blocks,
                planned,
                mode=mode,
                status_policy=status_policy,
                batch=batch,
                actor_id=actor_id,
                saved=saved_sections,
            )
            chrome: list[dict[str, Any]] = []
            if (
                await apply_bundle_chrome(
                    session,
                    site.menus,
                    site.chrome,
                    mode=mode,
                    status_policy=status_policy,
                    actor_id=actor_id,
                    written=chrome,
                )
                and on_chrome_changed is not None
            ):
                on_chrome_changed()
            # The site changed since the plan, so an entry it skipped is written after all.
            if named_in(_written(entries, site.synced_blocks, chrome, planned), unstored):
                raise BundleError("Import conflicted with a concurrent page change; please retry.")
            await session.flush()
            if snapshotted_page_ids and settings.max_snapshots_per_page > 0:
                await prune_snapshots_for_pages(
                    session, snapshotted_page_ids, keep=settings.max_snapshots_per_page
                )
    except UniqueViolationError as exc:
        raise BundleError("Import conflicted with a concurrent page change; please retry.") from exc

    planned = replace(planned, batch_id=batch_id, snapshots_created=snapshots_created)
    content = _written(entries, site.synced_blocks, chrome, planned)
    return _with_takeovers(planned, entries, takeovers), content


def _written(
    pages: Sequence[Mapping[str, Any]],
    sections: Sequence[Mapping[str, Any]],
    chrome: Sequence[Mapping[str, Any]],
    report: ImportReport,
) -> list[Any]:
    """Return the entries of a bundle that an import writes, by its report."""
    saved = {*report.synced_created, *report.synced_updated}
    return [
        *(
            entry
            for entry, diff in zip(pages, report.diffs, strict=True)
            if diff.action in ("create", "update")
        ),
        *(item for item in sections if item["slug"] in saved),
        *chrome,
    ]


def _apply(
    page: Page,
    entry: Mapping[str, Any],
    status: str,
    published_at: datetime | None,
) -> None:
    """Set on ``page`` what the bundle entry says."""
    live = status == "published"
    page.title = entry["title"]
    page.description = entry["description"]
    page.og_image = entry["og_image"]
    page.noindex = entry["noindex"]
    # A canonical URL belongs to its site and no snapshot holds it: fill in, never replace.
    if entry["canonical_url"] and not page.canonical_url:
        page.canonical_url = entry["canonical_url"]
    if entry["is_homepage"]:
        page.is_homepage = True
    if entry.get("header_slug_set"):
        page.header_slug = entry["header_slug"]
    if entry.get("footer_slug_set"):
        page.footer_slug = entry["footer_slug"]
    page.status = status
    page.blocks = entry["blocks"]
    page.published_at = published_at
    page.published_title = entry["title"] if live else None
    page.published_description = entry["description"] if live else None
    page.published_og_image = entry["og_image"] if live else None
    page.published_blocks = copy.deepcopy(entry["blocks"]) if live else None


async def _homepage_claims(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    entries: Sequence[dict[str, Any]],
    *,
    mode: str,
    status_policy: str,
) -> tuple[list[dict[str, Any]], set[tuple[str, str]]]:
    """Settle which entries become a homepage, and which of those take it from another page.

    An import only gives the mark. It takes it from a page only for one that goes live, and
    not with ``create_only``, which changes no existing page.
    """
    stmt = sa.select(Page.locale, Page.slug).where(Page.is_homepage.is_(True))
    holders: dict[str, set[str]] = {}
    for locale, slug in (await session.execute(stmt)).all():
        holders.setdefault(locale, set()).add(slug)
    settled: list[dict[str, Any]] = []
    takeovers: set[tuple[str, str]] = set()
    for entry in entries:
        claims = bool(entry["is_homepage"])
        if claims and holders.get(entry["locale"], set()) - {entry["slug"]}:
            live = _effective_status(entry["status"], status_policy) == "published"
            claims = live and mode != "create_only"
            if claims:
                takeovers.add((entry["locale"], entry["slug"]))
        settled.append({**entry, "is_homepage": claims})
    return settled, takeovers


def _with_takeovers(
    report: ImportReport,
    entries: Sequence[Mapping[str, Any]],
    takeovers: set[tuple[str, str]],
) -> ImportReport:
    """Add to ``report`` the homepages that this import moves."""
    moved = {
        entry["slug"]
        for entry, diff in zip(entries, report.diffs, strict=True)
        if diff.action in ("create", "update") and (entry["locale"], entry["slug"]) in takeovers
    }
    return replace(report, homepages=tuple(sorted(moved)))


async def _load_existing_by_key(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    slugs: Sequence[str],
) -> dict[tuple[str, str], Page]:
    rows = list((await session.scalars(sa.select(Page).where(Page.slug.in_(slugs)))).all())
    return {(page.locale, page.slug): page for page in rows}


def _effective_status(incoming: str, status_policy: str) -> str:
    return "draft" if status_policy == "draft" else incoming


def _effective_published_at(
    target_status: str,
    incoming_published_at: datetime | None,
    existing: Page | None,
    *,
    now: datetime,
) -> datetime | None:
    if target_status != "published":
        return existing.published_at if existing is not None else incoming_published_at
    if incoming_published_at is not None:
        return incoming_published_at
    if existing is not None and existing.published_at is not None:
        return existing.published_at
    return now


def _same_content(page: Page, entry: Mapping[str, Any]) -> bool:
    """Return whether the draft of ``page`` reads as the bundle entry does."""
    return (page.title, page.description, page.og_image, page.blocks or []) == (
        entry["title"],
        entry["description"],
        entry["og_image"],
        entry["blocks"],
    )


def _page_changed(page: Page, entry: Mapping[str, Any], target_status: str) -> bool:
    return (
        not _same_content(page, entry)
        or page.noindex != entry["noindex"]
        or bool(entry["canonical_url"] and not page.canonical_url)
        or bool(entry["is_homepage"] and not page.is_homepage)
        or bool(entry.get("header_slug_set") and page.header_slug != entry["header_slug"])
        or bool(entry.get("footer_slug_set") and page.footer_slug != entry["footer_slug"])
        or page.status != target_status
        # The draft matches, but visitors still see the copy published before it.
        or (target_status == "published" and page.has_unpublished_changes)
    )


def _plan_report(
    entries: Sequence[dict[str, Any]],
    existing_by_key: Mapping[tuple[str, str], Page],
    *,
    mode: str,
    status_policy: str,
    dry_run: bool,
    batch_id: str | None,
    snapshots_created: int,
) -> ImportReport:
    created: list[str] = []
    updated: list[str] = []
    unchanged: list[str] = []
    skipped: list[str] = []
    diffs: list[PageDiff] = []

    for entry in entries:
        slug, title, blocks = entry["slug"], entry["title"], entry["blocks"]
        target_status = _effective_status(entry["status"], status_policy)
        existing = existing_by_key.get((entry["locale"], slug))

        if existing is None:
            if mode == "update_only":
                bucket, action, reason = (
                    skipped,
                    "skip",
                    "Page does not exist in target environment",
                )
            else:
                bucket, action, reason = created, "create", ""
        elif mode == "create_only":
            bucket, action, reason = skipped, "skip", "Page already exists"
        elif not _page_changed(existing, entry, target_status):
            bucket, action, reason = unchanged, "unchanged", "Already matches bundle"
        else:
            bucket, action, reason = updated, "update", ""

        bucket.append(slug)
        diffs.append(
            PageDiff(
                slug=slug,
                title=title,
                action=action,
                status=target_status,
                block_count=len(blocks),
                current_title=existing.title if existing is not None else None,
                current_status=existing.status if existing is not None else None,
                current_block_count=len(existing.blocks or ()) if existing is not None else 0,
                reason=reason,
            )
        )

    return ImportReport(
        dry_run=dry_run,
        mode=mode,
        status_policy=status_policy,
        batch_id=batch_id,
        created=tuple(created),
        updated=tuple(updated),
        unchanged=tuple(unchanged),
        skipped=tuple(skipped),
        snapshots_created=snapshots_created,
        diffs=tuple(diffs),
    )
