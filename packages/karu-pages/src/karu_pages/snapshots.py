"""Automatic and manual page snapshots with single-page and batch rollback."""

from __future__ import annotations

import copy
import secrets
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from karu import dates, db, services_of
from karu.db import NotFoundError
from karu.i18n import gettext_noop
from sqlalchemy.ext.asyncio import AsyncSession

from karu_pages.models import Page, PageSnapshot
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
    if page.is_published:
        # The title also says that this snapshot knows what visitors saw (``restore_policy``).
        snap.published_title = page.live_title
        snap.published_description = page.live_description
        snap.published_og_image = page.live_og_image
        if page.has_unpublished_changes:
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
