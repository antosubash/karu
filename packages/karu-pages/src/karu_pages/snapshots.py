"""Automatic and manual page snapshots with single-page and batch rollback."""

from __future__ import annotations

import copy
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from karu import dates, db, services_of
from karu.db import NotFoundError, UniqueViolationError
from karu.i18n import gettext_noop
from sqlalchemy.ext.asyncio import AsyncSession

from karu_pages.blocks import BlockValidationError, validate_blocks
from karu_pages.chrome_cache import bump_chrome_cache_generation
from karu_pages.events import SnapshotRestored, emit
from karu_pages.models import Page, PageSnapshot
from karu_pages.redirects import clear_redirect_for_slug
from karu_pages.settings import Settings

SNAPSHOT_REASON_LABELS: dict[str, str] = {
    "manual": gettext_noop("Manual snapshot"),
    "before_update": gettext_noop("Before edit"),
    "before_publish": gettext_noop("Before publish"),
    "before_unpublish": gettext_noop("Before unpublish"),
    "before_delete": gettext_noop("Before delete"),
    "before_import": gettext_noop("Before import"),
    "before_restore": gettext_noop("Before restore"),
}


#: The draft blocks of a snapshot, and its published blocks where those differ.
type _ValidatedBlocks = tuple[list[dict[str, Any]], list[dict[str, Any]] | None]


class SnapshotRestoreError(ValueError):
    """Raised when restoring a snapshot cannot be applied cleanly."""


@dataclass(frozen=True, slots=True)
class BatchRestoreReport:
    """Summary of rolling back a snapshot batch."""

    batch_id: str
    restored: tuple[str, ...]
    safety_batch_id: str | None


def new_batch_id(prefix: str = "snap") -> str:
    """Return a unique, URL-safe identifier grouping snapshots taken together."""
    stamp = dates.now().strftime("%Y%m%d%H%M%S")
    return f"{prefix}_{stamp}_{secrets.token_hex(4)}"


async def detach_page_snapshots(session: AsyncSession, page_id: int) -> None:
    """Detach all snapshots from a page before deleting it.

    Prevents SQLite rowid reuse from ever linking a deleted page's snapshots to a
    newly created unrelated page.
    """
    await session.execute(
        sa.update(PageSnapshot).where(PageSnapshot.page_id == page_id).values(page_id=None)
    )


async def record_snapshot(
    session: AsyncSession,
    page: Page,
    *,
    reason: str = "manual",
    note: str = "",
    batch_id: str | None = None,
    author_id: str | None = None,
    max_snapshots: int | None = None,
    detach_page: bool = False,
    flush: bool = True,
    prune: bool = True,
) -> PageSnapshot:
    """Record a point-in-time snapshot of ``page`` inside an existing DB transaction."""
    clean_reason = reason if reason in SNAPSHOT_REASON_LABELS else "manual"
    clean_note = note.strip()[:255]
    stored_page_id = None if detach_page else page.id
    snap = PageSnapshot(
        title=page.title,
        slug=page.slug,
        locale=page.locale,
        page_id=stored_page_id,
        batch_id=batch_id,
        reason=clean_reason,
        note=clean_note,
        description=page.description,
        og_image=page.og_image,
        noindex=page.noindex,
        header_slug=page.header_slug,
        footer_slug=page.footer_slug,
        status=page.status,
        blocks=copy.deepcopy(page.blocks or []),
        published_at=page.published_at,
        author_id=author_id,
    )
    if page.has_unpublished_changes:
        snap.published_title = page.live_title
        snap.published_description = page.live_description
        snap.published_og_image = page.live_og_image
        snap.published_blocks = copy.deepcopy(page.live_blocks)
    session.add(snap)
    if flush:
        await session.flush()

    if prune and stored_page_id is not None:
        cap = (
            services_of(Settings).max_snapshots_per_page if max_snapshots is None else max_snapshots
        )
        if cap > 0:
            await prune_snapshots_for_pages(session, (stored_page_id,), keep=cap)
    return snap


async def prune_snapshots_for_pages(
    session: AsyncSession,
    page_ids: Sequence[int],
    *,
    keep: int,
) -> None:
    """Prune snapshots beyond ``keep`` per page across all ``page_ids`` in one query."""
    unique_ids = tuple(dict.fromkeys(page_ids))
    if keep <= 0 or not unique_ids:
        return
    ranked = (
        sa.select(
            PageSnapshot.id.label("snap_id"),
            sa.func.row_number()
            .over(
                partition_by=PageSnapshot.page_id,
                order_by=(PageSnapshot.created_at.desc(), PageSnapshot.id.desc()),
            )
            .label("rn"),
        )
        .where(PageSnapshot.page_id.in_(unique_ids))
        .subquery()
    )
    stale_ids = list(
        (await session.scalars(sa.select(ranked.c.snap_id).where(ranked.c.rn > keep))).all()
    )
    if stale_ids:
        await session.execute(sa.delete(PageSnapshot).where(PageSnapshot.id.in_(stale_ids)))


async def create_snapshot(
    page_id: int,
    *,
    note: str = "",
    author_id: str | None = None,
    reason: str = "manual",
    batch_id: str | None = None,
) -> PageSnapshot:
    """Take a snapshot of one page by primary key."""
    async with db.session() as session:
        page = await session.get(Page, page_id)
        if page is None:
            raise NotFoundError("Page was not found.")
        return await record_snapshot(
            session, page, reason=reason, note=note, batch_id=batch_id, author_id=author_id
        )


async def snapshot_all_pages(
    *,
    note: str = "",
    author_id: str | None = None,
    reason: str = "manual",
    batch_prefix: str = "snap",
) -> tuple[str | None, list[PageSnapshot]]:
    """Take a grouped snapshot of every page currently in the database."""
    cap = services_of(Settings).max_snapshots_per_page
    async with db.session() as session:
        pages = list((await session.scalars(sa.select(Page).order_by(Page.slug.asc()))).all())
        if not pages:
            return None, []
        batch_id = new_batch_id(batch_prefix)
        snaps = [
            await record_snapshot(
                session,
                page,
                reason=reason,
                note=note,
                batch_id=batch_id,
                author_id=author_id,
                flush=False,
                prune=False,
            )
            for page in pages
        ]
        await session.flush()
        if cap > 0:
            await prune_snapshots_for_pages(session, [page.id for page in pages], keep=cap)
        return batch_id, snaps


async def list_snapshots(
    *,
    page_id: int | None = None,
    slug: str | None = None,
    batch_id: str | None = None,
    limit: int = 100,
) -> list[PageSnapshot]:
    """Return snapshots ordered newest first, optionally filtered by page, slug, or batch."""
    stmt = sa.select(PageSnapshot).order_by(PageSnapshot.created_at.desc(), PageSnapshot.id.desc())
    if page_id is not None:
        stmt = stmt.where(PageSnapshot.page_id == page_id)
    if slug:
        stmt = stmt.where(PageSnapshot.slug == slug.strip())
    if batch_id:
        stmt = stmt.where(PageSnapshot.batch_id == batch_id.strip())
    async with db.session(read_only=True) as session:
        return list((await session.scalars(stmt.limit(max(1, min(limit, 500))))).all())


async def summarize_batches(batch_ids: Sequence[str]) -> list[dict[str, Any]]:
    """Return true, unfiltered counts and slugs for each batch ID in ``batch_ids``."""
    ordered_ids = list(dict.fromkeys(b for b in batch_ids if b))
    if not ordered_ids:
        return []
    default_locale = services_of(Settings).default_locale
    stmt = (
        sa.select(
            PageSnapshot.batch_id,
            PageSnapshot.reason,
            PageSnapshot.note,
            PageSnapshot.locale,
            PageSnapshot.slug,
            PageSnapshot.created_at,
        )
        .where(PageSnapshot.batch_id.in_(ordered_ids))
        .order_by(PageSnapshot.created_at.desc(), PageSnapshot.id.desc())
    )
    async with db.session(read_only=True) as session:
        rows = (await session.execute(stmt)).all()

    by_batch: dict[str, dict[str, Any]] = {}
    seen_by_batch: dict[str, set[tuple[str, str]]] = {}
    for row_batch_id, reason, note, loc, slug, created_at in rows:
        if not row_batch_id:
            continue
        key = (loc or default_locale, slug)
        label = slug if key[0] == default_locale else f"{slug} ({key[0]})"
        entry = by_batch.get(row_batch_id)
        if entry is None:
            seen_by_batch[row_batch_id] = {key}
            by_batch[row_batch_id] = {
                "batch_id": row_batch_id,
                "reason": reason,
                "note": note,
                "count": 1,
                "slugs": [label],
                "created_at": created_at,
            }
        elif key not in seen_by_batch[row_batch_id]:
            seen_by_batch[row_batch_id].add(key)
            entry["slugs"].append(label)
            entry["count"] = len(seen_by_batch[row_batch_id])
    for entry in by_batch.values():
        entry["slugs"].sort()
    return [by_batch[bid] for bid in ordered_ids if bid in by_batch]


async def restore_snapshot(
    snapshot_id: int, *, actor_id: str | None = None
) -> tuple[Page, PageSnapshot | None]:
    """Restore one snapshot (recreating the page if deleted) after taking a safety backup."""
    settings = services_of(Settings)
    try:
        async with db.session() as session:
            snapshot = await session.get(PageSnapshot, snapshot_id)
            if snapshot is None:
                raise NotFoundError("Snapshot was not found.")
            page, safety = await _apply_snapshot_in_session(
                session, snapshot, settings=settings, actor_id=actor_id, safety_batch_id=None
            )
    except UniqueViolationError as exc:
        raise SnapshotRestoreError(
            "Cannot restore snapshot because another page already uses its slug."
        ) from exc

    await bump_chrome_cache_generation()
    await emit(SnapshotRestored(snapshot_id, None, (page.slug,), actor_id=actor_id))
    return page, safety


async def restore_batch(
    batch_id: str,
    *,
    actor_id: str | None = None,
) -> BatchRestoreReport:
    """Atomically roll back every page snapshot belonging to ``batch_id``."""
    clean_batch = batch_id.strip()
    settings = services_of(Settings)
    try:
        async with db.session() as session:
            raw_snapshots = list(
                (
                    await session.scalars(
                        sa.select(PageSnapshot)
                        .where(PageSnapshot.batch_id == clean_batch)
                        .order_by(PageSnapshot.id.asc())
                    )
                ).all()
            )
            if not raw_snapshots:
                raise NotFoundError(f"No snapshots were found for batch {clean_batch!r}.")

            snapshots = _deduplicate_batch_snapshots(raw_snapshots)
            validated_by_id: dict[int, _ValidatedBlocks] = {}
            target_keys: set[tuple[str, str]] = set()
            for snapshot in snapshots:
                key = (snapshot.locale, snapshot.slug)
                if key in target_keys:
                    raise SnapshotRestoreError(
                        f"Batch {clean_batch!r} contains duplicate target slug {snapshot.slug!r}."
                    )
                target_keys.add(key)
                validated_by_id[snapshot.id] = _validate_snapshot_blocks(snapshot, settings)

            existing_by_id, existing_by_key = await _load_batch_target_pages(session, snapshots)
            resolved: list[tuple[PageSnapshot, Page | None]] = []
            batch_page_ids: set[int] = set()
            for snapshot in snapshots:
                page = (
                    existing_by_id.get(snapshot.page_id)
                    if snapshot.page_id is not None
                    else existing_by_key.get((snapshot.locale, snapshot.slug))
                )
                if page is not None and page.id in batch_page_ids:
                    raise SnapshotRestoreError(
                        f"Batch {clean_batch!r} targets the same page more than once."
                    )
                if page is not None:
                    batch_page_ids.add(page.id)
                resolved.append((snapshot, page))

            target_slugs = {slug for _, slug in target_keys}
            clashes = list(
                (await session.scalars(sa.select(Page).where(Page.slug.in_(target_slugs)))).all()
            )
            for clash in clashes:
                if (clash.locale, clash.slug) in target_keys and clash.id not in batch_page_ids:
                    raise SnapshotRestoreError(
                        f"Cannot restore slug {clash.slug!r} because another page already uses it."
                    )

            safety_batch_id = new_batch_id("restore")
            safety_page_ids: list[int] = []

            parked = False
            for snapshot, page in resolved:
                if page is None:
                    continue
                await record_snapshot(
                    session,
                    page,
                    reason="before_restore",
                    note=f"Before restoring snapshot #{snapshot.id}",
                    batch_id=safety_batch_id,
                    author_id=actor_id,
                    max_snapshots=settings.max_snapshots_per_page,
                    flush=False,
                    prune=False,
                )
                safety_page_ids.append(page.id)
                if page.slug != snapshot.slug or page.locale != snapshot.locale:
                    page.slug = f"__park_{page.id}_{secrets.token_hex(4)}"
                    parked = True
            if parked:
                await session.flush()

            restored_slugs: list[str] = []
            for snapshot, page in resolved:
                validated = validated_by_id[snapshot.id]
                if page is not None:
                    _apply_fields_from_snapshot(page, snapshot, validated)
                    await clear_redirect_for_slug(session, locale=page.locale, slug=page.slug)
                    restored_slugs.append(page.slug)
                else:
                    recreated = await _recreate_page_from_snapshot(
                        session,
                        snapshot,
                        validated=validated,
                        actor_id=actor_id,
                    )
                    restored_slugs.append(recreated.slug)

            await session.flush()
            if safety_page_ids and settings.max_snapshots_per_page > 0:
                await prune_snapshots_for_pages(
                    session, safety_page_ids, keep=settings.max_snapshots_per_page
                )
            report = BatchRestoreReport(
                batch_id=clean_batch,
                restored=tuple(restored_slugs),
                safety_batch_id=safety_batch_id if safety_page_ids else None,
            )
    except UniqueViolationError as exc:
        raise SnapshotRestoreError(
            "Cannot restore batch because one of its slugs conflicts with another page."
        ) from exc

    await bump_chrome_cache_generation()
    await emit(
        SnapshotRestored(
            snapshot_id=None,
            batch_id=clean_batch,
            slugs=report.restored,
            actor_id=actor_id,
        )
    )
    return report


def serialize_snapshot(snap: PageSnapshot) -> dict[str, Any]:
    """Return a JSON-safe summary dictionary for Studio UI and API responses."""
    return {
        "id": snap.id,
        "page_id": snap.page_id,
        "batch_id": snap.batch_id,
        "reason": snap.reason,
        "reason_label": SNAPSHOT_REASON_LABELS.get(snap.reason, snap.reason),
        "note": snap.note,
        "title": snap.title,
        "slug": snap.slug,
        "locale": snap.locale,
        "status": snap.status,
        "block_count": len(snap.blocks or ()),
        "created_at": snap.created_at.isoformat() if snap.created_at else None,
    }


def _published_copy(
    snapshot: PageSnapshot, blocks: list[dict[str, Any]], published: list[dict[str, Any]] | None
) -> dict[str, Any]:
    """Return the ``Page.published_*`` values that a restore of ``snapshot`` gives back."""
    if snapshot.status != "published":
        return dict.fromkeys(
            ("published_title", "published_description", "published_og_image", "published_blocks")
        )
    if published is None:  # the draft was what visitors saw
        return {
            "published_title": snapshot.title,
            "published_description": snapshot.description,
            "published_og_image": snapshot.og_image,
            "published_blocks": copy.deepcopy(blocks),
        }
    return {
        "published_title": snapshot.published_title,
        "published_description": snapshot.published_description,
        "published_og_image": snapshot.published_og_image,
        "published_blocks": published,
    }


def _apply_fields_from_snapshot(
    page: Page,
    snapshot: PageSnapshot,
    validated: _ValidatedBlocks,
) -> None:
    blocks, published = validated
    page.title, page.slug, page.locale = snapshot.title, snapshot.slug, snapshot.locale
    page.description, page.og_image, page.noindex = (
        snapshot.description,
        snapshot.og_image,
        snapshot.noindex,
    )
    page.header_slug, page.footer_slug = snapshot.header_slug, snapshot.footer_slug
    page.status, page.blocks, page.published_at = (
        snapshot.status,
        blocks,
        snapshot.published_at,
    )
    for name, value in _published_copy(snapshot, blocks, published).items():
        setattr(page, name, value)
    page.version = (page.version or 1) + 1


def _deduplicate_batch_snapshots(snapshots: list[PageSnapshot]) -> list[PageSnapshot]:
    """Keep the newest snapshot per page/slug when a batch contains multiple entries."""
    by_key: dict[tuple[str, int | tuple[str, str]], PageSnapshot] = {}
    for snap in snapshots:
        key: tuple[str, int | tuple[str, str]] = (
            ("id", snap.page_id) if snap.page_id is not None else ("slug", (snap.locale, snap.slug))
        )
        by_key[key] = snap
    return list(by_key.values())


def _validate_snapshot_blocks(snapshot: PageSnapshot, settings: Settings) -> _ValidatedBlocks:
    try:
        published = snapshot.published_blocks
        return (
            validate_blocks(snapshot.blocks or [], settings.registry),
            None if published is None else validate_blocks(published, settings.registry),
        )
    except BlockValidationError as exc:
        raise SnapshotRestoreError(
            f"Snapshot #{snapshot.id} ({snapshot.slug}) cannot be restored: {exc}"
        ) from exc


async def _find_target_page(session: AsyncSession, snapshot: PageSnapshot) -> Page | None:
    if snapshot.page_id is not None:
        return await session.get(Page, snapshot.page_id)
    stmt = sa.select(Page).where(Page.locale == snapshot.locale, Page.slug == snapshot.slug)
    return (await session.scalars(stmt)).first()


async def _load_batch_target_pages(
    session: AsyncSession, snapshots: list[PageSnapshot]
) -> tuple[dict[int, Page], dict[tuple[str, str], Page]]:
    ids = [snap.page_id for snap in snapshots if snap.page_id is not None]
    slugs = [snap.slug for snap in snapshots if snap.page_id is None]
    by_id = (
        {p.id: p for p in (await session.scalars(sa.select(Page).where(Page.id.in_(ids)))).all()}
        if ids
        else {}
    )
    by_key = (
        {
            (p.locale, p.slug): p
            for p in (await session.scalars(sa.select(Page).where(Page.slug.in_(slugs)))).all()
        }
        if slugs
        else {}
    )
    return by_id, by_key


async def _recreate_page_from_snapshot(
    session: AsyncSession,
    snapshot: PageSnapshot,
    *,
    validated: _ValidatedBlocks,
    actor_id: str | None,
) -> Page:
    blocks, published = validated
    page = Page(
        title=snapshot.title,
        slug=snapshot.slug,
        locale=snapshot.locale,
        description=snapshot.description,
        og_image=snapshot.og_image,
        noindex=snapshot.noindex,
        header_slug=snapshot.header_slug,
        footer_slug=snapshot.footer_slug,
        status=snapshot.status,
        blocks=blocks,
        **_published_copy(snapshot, blocks, published),
        published_at=snapshot.published_at,
        author_id=actor_id or snapshot.author_id,
    )
    session.add(page)
    await session.flush()
    await clear_redirect_for_slug(session, locale=page.locale, slug=page.slug)
    await session.execute(
        sa.update(PageSnapshot)
        .where(
            PageSnapshot.page_id.is_(None),
            PageSnapshot.locale == page.locale,
            PageSnapshot.slug == page.slug,
        )
        .values(page_id=page.id)
    )
    snapshot.page_id = page.id
    return page


async def _assert_no_slug_clash(
    session: AsyncSession, locale: str, slug: str, *, exclude_id: int | None = None
) -> None:
    stmt = sa.select(Page).where(Page.locale == locale, Page.slug == slug)
    if exclude_id is not None:
        stmt = stmt.where(Page.id != exclude_id)
    if (await session.scalars(stmt)).first() is not None:
        raise SnapshotRestoreError(
            f"Cannot restore slug {slug!r} because another page already uses it."
        )


async def _apply_snapshot_in_session(
    session: AsyncSession,
    snapshot: PageSnapshot,
    *,
    settings: Settings,
    actor_id: str | None,
    safety_batch_id: str | None,
) -> tuple[Page, PageSnapshot | None]:
    validated = _validate_snapshot_blocks(snapshot, settings)
    page = await _find_target_page(session, snapshot)

    if page is not None:
        if page.slug != snapshot.slug or page.locale != snapshot.locale:
            await _assert_no_slug_clash(session, snapshot.locale, snapshot.slug, exclude_id=page.id)
        safety = await record_snapshot(
            session,
            page,
            reason="before_restore",
            note=f"Before restoring snapshot #{snapshot.id}",
            batch_id=safety_batch_id,
            author_id=actor_id,
            max_snapshots=settings.max_snapshots_per_page,
        )
        _apply_fields_from_snapshot(page, snapshot, validated)
        await clear_redirect_for_slug(session, locale=page.locale, slug=page.slug)
        await session.flush()
        return page, safety

    await _assert_no_slug_clash(session, snapshot.locale, snapshot.slug)
    recreated = await _recreate_page_from_snapshot(
        session, snapshot, validated=validated, actor_id=actor_id
    )
    await session.flush()
    return recreated, None
