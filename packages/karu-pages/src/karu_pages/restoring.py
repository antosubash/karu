"""Restoring one snapshot or a whole batch, after saving the pages as they are."""

from __future__ import annotations

import copy
import secrets
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from karu import db, services_of
from karu.db import NotFoundError, UniqueViolationError
from sqlalchemy.ext.asyncio import AsyncSession

from karu_pages.blocks import BlockValidationError, validate_blocks
from karu_pages.chrome_cache import bump_chrome_cache_generation
from karu_pages.events import SnapshotRestored, emit
from karu_pages.models import Page, PageSnapshot
from karu_pages.redirects import (
    clear_redirect_for_slug,
    clear_redirects_for_slugs,
    record_slug_redirect,
)
from karu_pages.restore_policy import has_live_copy, keeps_live_version, restored_address
from karu_pages.settings import Settings
from karu_pages.snapshots import new_batch_id, prune_snapshots_for_pages, record_snapshot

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
    unpublished: tuple[str, ...] = ()
    """Restored pages that are live and now have unpublished changes."""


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
            validated_by_id = {
                snapshot.id: _validate_snapshot_blocks(snapshot, settings) for snapshot in snapshots
            }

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

            target_keys: set[tuple[str, str]] = set()
            for snapshot, page in resolved:
                key = restored_address(snapshot, page)
                if key in target_keys:
                    raise SnapshotRestoreError(
                        f"Batch {clean_batch!r} contains duplicate target slug {key[1]!r}."
                    )
                target_keys.add(key)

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

            moved: list[tuple[Page, str, str, bool]] = []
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
                if (page.locale, page.slug) != restored_address(snapshot, page):
                    moved.append((page, page.locale, page.slug, page.is_published))
                    page.slug = f"__park_{page.id}_{secrets.token_hex(4)}"
            if moved:
                await session.flush()

            restored_slugs: list[str] = []
            unpublished: list[str] = []
            cleared_redirects: list[tuple[str, str]] = []
            for snapshot, page in resolved:
                validated = validated_by_id[snapshot.id]
                if page is not None:
                    _apply_fields_from_snapshot(page, snapshot, validated)
                    cleared_redirects.append((page.locale, page.slug))
                    restored_slugs.append(page.slug)
                    if page.has_unpublished_changes:
                        unpublished.append(page.slug)
                else:
                    recreated = await _recreate_page_from_snapshot(
                        session,
                        snapshot,
                        validated=validated,
                        actor_id=actor_id,
                    )
                    restored_slugs.append(recreated.slug)

            if cleared_redirects:
                await clear_redirects_for_slugs(session, cleared_redirects)
            await session.flush()
            for page, locale, slug, was_live in moved:
                if was_live and locale == page.locale and (locale, slug) not in target_keys:
                    await record_slug_redirect(
                        session, locale=locale, old_slug=slug, new_slug=page.slug
                    )
            if safety_page_ids and settings.max_snapshots_per_page > 0:
                await prune_snapshots_for_pages(
                    session, safety_page_ids, keep=settings.max_snapshots_per_page
                )
            report = BatchRestoreReport(
                batch_id=clean_batch,
                restored=tuple(restored_slugs),
                safety_batch_id=safety_batch_id if safety_page_ids else None,
                unpublished=tuple(unpublished),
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


def _published_copy(
    snapshot: PageSnapshot, blocks: list[dict[str, Any]], published: list[dict[str, Any]] | None
) -> dict[str, Any]:
    """Return the ``Page.published_*`` values that a restore of ``snapshot`` gives back."""
    if not has_live_copy(snapshot.status, snapshot.published_title):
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
    if keeps_live_version(snapshot, page):
        # Only what publishing carries over changes: the address and layout are live at once.
        if page.published_blocks is None:
            page.published_blocks = copy.deepcopy(page.live_blocks)
        page.published_title = page.live_title
        page.published_description = page.live_description
        page.published_og_image = page.live_og_image
        page.title, page.description, page.og_image = (
            snapshot.title,
            snapshot.description,
            snapshot.og_image,
        )
        page.blocks = blocks
        page.version = (page.version or 1) + 1
        return
    page.title, page.slug, page.locale = snapshot.title, snapshot.slug, snapshot.locale
    page.description, page.og_image, page.noindex = (
        snapshot.description,
        snapshot.og_image,
        snapshot.noindex,
    )
    page.header_slug, page.footer_slug = snapshot.header_slug, snapshot.footer_slug
    page.status, page.blocks, page.published_at = (
        _restored_status(snapshot),
        blocks,
        snapshot.published_at,
    )
    for name, value in _published_copy(snapshot, blocks, published).items():
        setattr(page, name, value)
    page.version = (page.version or 1) + 1


def _restored_status(snapshot: PageSnapshot) -> str:
    """Return the status of a page that was not live, or that gets the snapshot's live copy."""
    return "published" if has_live_copy(snapshot.status, snapshot.published_title) else "draft"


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
        status=_restored_status(snapshot),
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
        old_locale, old_slug, was_live = page.locale, page.slug, page.is_published
        target = restored_address(snapshot, page)
        if (old_locale, old_slug) != target:
            await _assert_no_slug_clash(session, *target, exclude_id=page.id)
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
        if was_live and old_locale == page.locale:
            await record_slug_redirect(
                session, locale=old_locale, old_slug=old_slug, new_slug=page.slug
            )
        await session.flush()
        return page, safety

    await _assert_no_slug_clash(session, snapshot.locale, snapshot.slug)
    recreated = await _recreate_page_from_snapshot(
        session, snapshot, validated=validated, actor_id=actor_id
    )
    await session.flush()
    return recreated, None
