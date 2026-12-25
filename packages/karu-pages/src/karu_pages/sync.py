"""Portable JSON export and transactional import for syncing pages across environments."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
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
    parse_bundle,
    parse_site,
    wrap_bundle,
)
from karu_pages.bundle_media import (
    add_media,
    export_media,
    find_existing,
    remove_media,
    rewrite,
)
from karu_pages.bundle_report import ImportReport, PageDiff
from karu_pages.bundle_sections import sections_used, sync_sections
from karu_pages.caching import bump_cache_generation
from karu_pages.components import ComponentRegistry
from karu_pages.events import PagesImported, emit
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


def serialize_page(page: Page) -> dict[str, Any]:
    """Serialize one page to its portable, environment-independent dict form."""
    return {
        "slug": page.slug,
        "locale": page.locale,
        "title": page.title,
        "description": page.description,
        "og_image": page.og_image,
        "canonical_url": page.canonical_url,
        "noindex": page.noindex,
        "is_homepage": page.is_homepage,
        "status": page.status,
        "published_at": page.published_at.isoformat() if page.published_at else None,
        "blocks": page.blocks or [],
    }


async def export_bundle(
    *,
    slugs: Sequence[str] | None = None,
    page_id: int | None = None,
    published_only: bool = False,
) -> dict[str, Any]:
    """Export selected (or all) pages into a deterministic bundle, with what they show.

    Their images and synced sections are included. Without a selection, every synced section
    is. Redirects, form messages, snapshots and schedules stay behind. ``missing_media`` lists
    addresses whose image is gone.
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

    async with db.session(read_only=True) as session:
        pages = [serialize_page(page) for page in (await session.scalars(stmt)).all()]
        sections = (await session.scalars(sa.select(SyncedBlock).order_by(SyncedBlock.slug))).all()
    everything = page_id is None and not slugs and not published_only
    if not everything:
        sections = sections_used(pages, sections)
    synced = [
        {
            "slug": item.slug,
            "name": item.name,
            "description": item.description,
            "blocks": item.blocks or [],
        }
        for item in sections
    ]
    media, missing = await export_media([pages, synced])
    bundle = wrap_bundle(pages, synced, media)
    if missing:
        bundle["missing_media"] = missing
    return bundle


def dumps_bundle(bundle: Mapping[str, Any]) -> str:
    """Serialize a bundle mapping to readable, diff-friendly JSON with trailing newline."""
    return json.dumps(bundle, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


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

    added: list[int] = []
    if not dry_run:
        new_addresses, added = await add_media(new_media, author_id=actor_id)
        addresses.update(new_addresses)
    try:
        report = await _write_site(
            _with_addresses(site, addresses),
            mode=mode,
            status_policy=status_policy,
            dry_run=dry_run,
            note=note.strip() or "Auto-snapshot before import",
            actor_id=actor_id,
        )
    except BaseException:
        await remove_media(added)
        raise
    return replace(report, media_added=len(new_media), media_reused=reused)


def _with_addresses(site: SiteBundle, addresses: Mapping[str, str]) -> SiteBundle:
    """Return ``site`` with its images named as they are here."""
    return SiteBundle(
        pages=[
            {
                **page,
                "blocks": rewrite(page["blocks"], addresses),
                "og_image": rewrite(page["og_image"], addresses),
                "canonical_url": rewrite(page["canonical_url"], addresses),
            }
            for page in site.pages
        ],
        synced_blocks=[
            {**item, "blocks": rewrite(item["blocks"], addresses)} for item in site.synced_blocks
        ],
        media=site.media,
    )


async def _write_site(
    site: SiteBundle,
    *,
    mode: str,
    status_policy: str,
    dry_run: bool,
    note: str,
    actor_id: str | None,
) -> ImportReport:
    """Plan the import of ``site`` and, unless ``dry_run``, apply it in one transaction."""
    settings = services_of(Settings)
    entries = site.pages
    slugs = [entry["slug"] for entry in entries]
    batch = new_batch_id("imp")
    if dry_run:
        async with db.session(read_only=True) as session:
            entries = await _keep_homepages(session, entries, status_policy)
            report = _plan_report(
                entries,
                await _load_existing_by_key(session, slugs),
                mode=mode,
                status_policy=status_policy,
                dry_run=True,
                batch_id=None,
                snapshots_created=0,
            )
            return await sync_sections(
                session,
                site.synced_blocks,
                report,
                mode=mode,
                status_policy=status_policy,
                batch=batch,
                actor_id=actor_id,
            )

    now = dates.now()
    try:
        async with db.session() as session:
            entries = await _keep_homepages(session, entries, status_policy)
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
                    await record_snapshot(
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
                # Only a page that goes live takes the homepage over from another one.
                if entry["is_homepage"] and target_status == "published":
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
            )
            await session.flush()
            if snapshotted_page_ids and settings.max_snapshots_per_page > 0:
                await prune_snapshots_for_pages(
                    session, snapshotted_page_ids, keep=settings.max_snapshots_per_page
                )
    except UniqueViolationError as exc:
        raise BundleError("Import conflicted with a concurrent page change; please retry.") from exc

    if planned.created or planned.updated or planned.synced_created or planned.synced_updated:
        await bump_cache_generation()
        await emit(
            PagesImported(
                created=planned.created,
                updated=planned.updated,
                skipped=planned.skipped,
                batch_id=batch_id,
                actor_id=actor_id,
            )
        )

    return replace(planned, batch_id=batch_id, snapshots_created=snapshots_created)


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
    if entry["canonical_url"] is not None:
        page.canonical_url = entry["canonical_url"]
    if entry["is_homepage"] is not None:
        page.is_homepage = entry["is_homepage"]
    page.status = status
    page.blocks = entry["blocks"]
    page.published_at = published_at
    page.published_title = entry["title"] if live else None
    page.published_description = entry["description"] if live else None
    page.published_og_image = entry["og_image"] if live else None
    page.published_blocks = copy.deepcopy(entry["blocks"]) if live else None


async def _keep_homepages(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    entries: Sequence[dict[str, Any]],
    status_policy: str,
) -> list[dict[str, Any]]:
    """Return ``entries`` where no draft claims a homepage that another page holds."""
    stmt = sa.select(Page.locale, Page.slug).where(Page.is_homepage.is_(True))
    holders: dict[str, set[str]] = {}
    for locale, slug in (await session.execute(stmt)).all():
        holders.setdefault(locale, set()).add(slug)
    return [
        {**entry, "is_homepage": None}
        if entry["is_homepage"]
        and _effective_status(entry["status"], status_policy) != "published"
        and holders.get(entry["locale"], set()) - {entry["slug"]}
        else entry
        for entry in entries
    ]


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


def _page_changed(page: Page, entry: Mapping[str, Any], target_status: str) -> bool:
    return (
        page.title != entry["title"]
        or page.description != entry["description"]
        or page.og_image != entry["og_image"]
        or page.noindex != entry["noindex"]
        or (entry["canonical_url"] is not None and page.canonical_url != entry["canonical_url"])
        or (entry["is_homepage"] is not None and page.is_homepage != entry["is_homepage"])
        or page.status != target_status
        or (page.blocks or []) != entry["blocks"]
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
