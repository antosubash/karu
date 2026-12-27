"""Automatic and manual content snapshots with single-entry and batch rollback."""

from __future__ import annotations

import copy
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import batched
from typing import Any

import sqlalchemy as sa
from karu import dates, db, services_of
from karu.db import NotFoundError, UniqueViolationError
from karu.i18n import gettext_noop
from karu_pages import BlockValidationError, validate_blocks
from karu_pages.settings import Settings as PagesSettings
from sqlalchemy.ext.asyncio import AsyncSession

from karu_content.caching import bump_content_cache_generation
from karu_content.collections import validate_custom_fields
from karu_content.events import ContentSnapshotRestored, EntryUpdated, emit
from karu_content.models import ContentEntry, ContentEntryTag, ContentSnapshot, ContentTag
from karu_content.redirects import public_address, remember_move
from karu_content.settings import Settings
from karu_content.sync_markdown import sync_entry_tags

SNAPSHOT_REASON_LABELS: dict[str, str] = {
    "manual": gettext_noop("Manual snapshot"),
    "before_update": gettext_noop("Before edit"),
    "before_publish": gettext_noop("Before publish"),
    "before_unpublish": gettext_noop("Before unpublish"),
    "before_delete": gettext_noop("Before delete"),
    "before_sync": gettext_noop("Before sync"),
    "before_restore": gettext_noop("Before restore"),
}


class SnapshotRestoreError(ValueError):
    """Raised when restoring a content snapshot cannot be applied cleanly."""


@dataclass(frozen=True, slots=True)
class BatchRestoreReport:
    """Summary of rolling back a content snapshot batch."""

    batch_id: str
    restored: tuple[str, ...]
    safety_batch_id: str | None


def new_batch_id(prefix: str = "snap") -> str:
    """Return a unique, URL-safe identifier grouping snapshots taken together."""
    stamp = dates.now().strftime("%Y%m%d%H%M%S")
    return f"{prefix}_{stamp}_{secrets.token_hex(4)}"


async def detach_entry_snapshots(session: AsyncSession, entry_id: int) -> None:
    """Detach all snapshots from an entry before deleting it.

    Prevents SQLite rowid reuse from linking a deleted entry's snapshots to a new entry.
    """
    await session.execute(
        sa.update(ContentSnapshot).where(ContentSnapshot.entry_id == entry_id).values(entry_id=None)
    )


async def entry_tag_names_bulk(
    session: AsyncSession,
    entry_ids: Sequence[int],
) -> dict[int, list[str]]:
    """Load ordered tag names for ``entry_ids`` in a single query."""
    unique_ids = tuple(dict.fromkeys(entry_ids))
    if not unique_ids:
        return {}
    rows = (
        await session.execute(
            sa.select(ContentEntryTag.entry_id, ContentTag.name)
            .join(ContentTag, ContentTag.id == ContentEntryTag.tag_id)
            .where(ContentEntryTag.entry_id.in_(unique_ids))
            .order_by(ContentTag.name.asc())
        )
    ).all()
    by_entry: dict[int, list[str]] = {eid: [] for eid in unique_ids}
    for eid, name in rows:
        by_entry.setdefault(eid, []).append(name)
    return by_entry


async def record_snapshot(
    session: AsyncSession,
    entry: ContentEntry,
    *,
    reason: str = "manual",
    note: str = "",
    batch_id: str | None = None,
    author_id: str | None = None,
    max_snapshots: int | None = None,
    detach_entry: bool = False,
    flush: bool = True,
    prune: bool = True,
    tag_names: Sequence[str] | None = None,
) -> ContentSnapshot:
    """Record a point-in-time snapshot of ``entry`` inside an existing DB transaction."""
    clean_reason = reason if reason in SNAPSHOT_REASON_LABELS else "manual"
    clean_note = note.strip()[:255]
    stored_entry_id = None if detach_entry else entry.id
    if tag_names is None:
        resolved_tags = (await entry_tag_names_bulk(session, (entry.id,))).get(entry.id, [])
    else:
        resolved_tags = [str(t) for t in tag_names]

    snap = ContentSnapshot(
        collection_slug=entry.collection_slug,
        title=entry.title,
        slug=entry.slug,
        locale=entry.locale,
        entry_id=stored_entry_id,
        batch_id=batch_id,
        reason=clean_reason,
        note=clean_note,
        summary=entry.summary,
        body_format=entry.body_format,
        body_markdown=entry.body_markdown,
        blocks=copy.deepcopy(entry.blocks or []),
        fields=copy.deepcopy(entry.fields or {}),
        tags=list(resolved_tags),
        cover_image=entry.cover_image,
        status=entry.status,
        published_at=entry.published_at,
        publish_at=entry.publish_at,
        author_id=author_id,
        author_name=entry.author_name,
        reading_minutes=entry.reading_minutes,
    )
    session.add(snap)
    if flush:
        await session.flush()

    if prune and stored_entry_id is not None:
        cap = (
            services_of(Settings).max_snapshots_per_entry
            if max_snapshots is None
            else max_snapshots
        )
        if cap > 0:
            await prune_snapshots_for_entries(session, (stored_entry_id,), keep=cap)
    return snap


async def prune_snapshots_for_entries(
    session: AsyncSession,
    entry_ids: Sequence[int],
    *,
    keep: int,
) -> None:
    """Prune snapshots beyond ``keep`` per entry across all ``entry_ids`` in one query."""
    unique_ids = tuple(dict.fromkeys(entry_ids))
    if keep <= 0 or not unique_ids:
        return
    ranked = (
        sa.select(
            ContentSnapshot.id.label("snap_id"),
            sa.func.row_number()
            .over(
                partition_by=ContentSnapshot.entry_id,
                order_by=(ContentSnapshot.created_at.desc(), ContentSnapshot.id.desc()),
            )
            .label("rn"),
        )
        .where(ContentSnapshot.entry_id.in_(unique_ids))
        .subquery()
    )
    stale_ids = list(
        (await session.scalars(sa.select(ranked.c.snap_id).where(ranked.c.rn > keep))).all()
    )
    if stale_ids:
        await session.execute(sa.delete(ContentSnapshot).where(ContentSnapshot.id.in_(stale_ids)))


async def create_snapshot(
    entry_id: int,
    *,
    note: str = "",
    author_id: str | None = None,
    reason: str = "manual",
    batch_id: str | None = None,
) -> ContentSnapshot:
    """Take a snapshot of one content entry by primary key."""
    async with db.session() as session:
        entry = await session.get(ContentEntry, entry_id)
        if entry is None:
            raise NotFoundError("Entry was not found.")
        return await record_snapshot(
            session, entry, reason=reason, note=note, batch_id=batch_id, author_id=author_id
        )


async def snapshot_all_entries(
    *,
    collection_slug: str | None = None,
    note: str = "",
    author_id: str | None = None,
    reason: str = "manual",
    batch_prefix: str = "snap",
) -> tuple[str | None, list[ContentSnapshot]]:
    """Take a grouped snapshot of every content entry (optionally scoped to one collection)."""
    cap = services_of(Settings).max_snapshots_per_entry
    stmt = sa.select(ContentEntry).order_by(
        ContentEntry.collection_slug.asc(), ContentEntry.slug.asc()
    )
    if collection_slug:
        stmt = stmt.where(ContentEntry.collection_slug == collection_slug.strip())
    async with db.session() as session:
        entries = list((await session.scalars(stmt)).all())
        if not entries:
            return None, []
        tags_by_entry = await entry_tag_names_bulk(session, [e.id for e in entries])
        batch_id = new_batch_id(batch_prefix)
        snaps = [
            await record_snapshot(
                session,
                entry,
                reason=reason,
                note=note,
                batch_id=batch_id,
                author_id=author_id,
                flush=False,
                prune=False,
                tag_names=tags_by_entry.get(entry.id, []),
            )
            for entry in entries
        ]
        await session.flush()
        if cap > 0:
            await prune_snapshots_for_entries(session, [e.id for e in entries], keep=cap)
        return batch_id, snaps


async def list_snapshots(
    *,
    entry_id: int | None = None,
    collection_slug: str | None = None,
    slug: str | None = None,
    batch_id: str | None = None,
    limit: int = 100,
) -> list[ContentSnapshot]:
    """Return snapshots ordered newest first, optionally filtered by entry, collection, or batch."""
    stmt = sa.select(ContentSnapshot).order_by(
        ContentSnapshot.created_at.desc(), ContentSnapshot.id.desc()
    )
    if entry_id is not None:
        stmt = stmt.where(ContentSnapshot.entry_id == entry_id)
    if collection_slug:
        stmt = stmt.where(ContentSnapshot.collection_slug == collection_slug.strip())
    if slug:
        stmt = stmt.where(ContentSnapshot.slug == slug.strip())
    if batch_id:
        stmt = stmt.where(ContentSnapshot.batch_id == batch_id.strip())
    async with db.session(read_only=True) as session:
        return list((await session.scalars(stmt.limit(max(1, min(limit, 500))))).all())


async def summarize_batches(batch_ids: Sequence[str]) -> list[dict[str, Any]]:
    """Return true, unfiltered counts and entry labels for each batch ID in ``batch_ids``."""
    ordered_ids = list(dict.fromkeys(b for b in batch_ids if b))
    if not ordered_ids:
        return []
    default_locale = services_of(Settings).default_locale
    stmt = (
        sa.select(
            ContentSnapshot.batch_id,
            ContentSnapshot.reason,
            ContentSnapshot.note,
            ContentSnapshot.collection_slug,
            ContentSnapshot.locale,
            ContentSnapshot.slug,
            ContentSnapshot.created_at,
        )
        .where(ContentSnapshot.batch_id.in_(ordered_ids))
        .order_by(ContentSnapshot.created_at.desc(), ContentSnapshot.id.desc())
    )
    async with db.session(read_only=True) as session:
        rows = (await session.execute(stmt)).all()

    by_batch: dict[str, dict[str, Any]] = {}
    seen_by_batch: dict[str, set[tuple[str, str, str]]] = {}
    for row_batch_id, reason, note, col, loc, slug, created_at in rows:
        if not row_batch_id:
            continue
        key = (col, loc or default_locale, slug)
        label = f"{col}/{slug}" if key[1] == default_locale else f"{col}/{slug} ({key[1]})"
        item = by_batch.get(row_batch_id)
        if item is None:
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
            item["slugs"].append(label)
            item["count"] = len(seen_by_batch[row_batch_id])
    for item in by_batch.values():
        item["slugs"].sort()
    return [by_batch[bid] for bid in ordered_ids if bid in by_batch]


async def restore_snapshot(
    snapshot_id: int,
    *,
    actor_id: str | None = None,
) -> tuple[ContentEntry, ContentSnapshot | None]:
    """Restore one snapshot (recreating the entry if deleted) after taking a safety backup."""
    settings = services_of(Settings)
    pages_settings = services_of(PagesSettings)
    try:
        async with db.session() as session:
            snapshot = await session.get(ContentSnapshot, snapshot_id)
            if snapshot is None:
                raise NotFoundError("Snapshot was not found.")
            validated_blocks, validated_fields = _validate_snapshot_payload(
                snapshot, settings, pages_settings
            )
            entry = await _find_target_entry(session, snapshot)
            safety: ContentSnapshot | None = None
            if entry is not None:
                safety = await record_snapshot(
                    session,
                    entry,
                    reason="before_restore",
                    note=f"Before restoring snapshot #{snapshot.id}",
                    author_id=actor_id,
                    max_snapshots=settings.max_snapshots_per_entry,
                )
                old_address = public_address(entry)
                _apply_fields_from_snapshot(entry, snapshot, validated_blocks, validated_fields)
                await session.flush()
                await remember_move(session, entry, old_address)
            else:
                entry = _build_entry_from_snapshot(
                    snapshot, validated_blocks, validated_fields, actor_id=actor_id
                )
                session.add(entry)
                await session.flush()
            await sync_entry_tags(session, entry.id, snapshot.tags or [])
            restored_key = f"{entry.collection_slug}/{entry.slug}"
            updated = EntryUpdated(entry.id, entry.collection_slug, entry.slug, entry.title)
    except UniqueViolationError as exc:
        raise SnapshotRestoreError(
            "Cannot restore snapshot because another entry already uses its slug."
        ) from exc

    await bump_content_cache_generation()
    await emit(updated)
    await emit(ContentSnapshotRestored(snapshot_id, None, (restored_key,), actor_id=actor_id))
    return entry, safety


async def restore_batch(
    batch_id: str,
    *,
    actor_id: str | None = None,
) -> BatchRestoreReport:
    """Atomically roll back every content entry snapshot belonging to ``batch_id``."""
    clean_batch = batch_id.strip()
    settings = services_of(Settings)
    pages_settings = services_of(PagesSettings)
    try:
        async with db.session() as session:
            raw_snapshots = list(
                (
                    await session.scalars(
                        sa.select(ContentSnapshot)
                        .where(ContentSnapshot.batch_id == clean_batch)
                        .order_by(ContentSnapshot.id.asc())
                    )
                ).all()
            )
            if not raw_snapshots:
                raise NotFoundError(f"No snapshots were found for batch {clean_batch!r}.")

            snapshots = _deduplicate_batch_snapshots(raw_snapshots)
            validated: dict[int, tuple[list[dict[str, Any]], dict[str, Any]]] = {}
            target_keys: set[tuple[str, str, str]] = set()
            for snapshot in snapshots:
                key = (snapshot.collection_slug, snapshot.locale, snapshot.slug)
                if key in target_keys:
                    raise SnapshotRestoreError(
                        f"Batch {clean_batch!r} contains duplicate target "
                        f"{snapshot.collection_slug}/{snapshot.slug!r}."
                    )
                target_keys.add(key)
                validated[snapshot.id] = _validate_snapshot_payload(
                    snapshot, settings, pages_settings
                )

            resolved: list[tuple[ContentSnapshot, ContentEntry | None]] = []
            batch_entry_ids: set[int] = set()
            await _lock_target_entries(session, snapshots)
            for snapshot in snapshots:
                entry = await _find_target_entry(session, snapshot)
                if entry is not None and entry.id in batch_entry_ids:
                    raise SnapshotRestoreError(
                        f"Batch {clean_batch!r} targets the same entry more than once."
                    )
                if entry is not None:
                    batch_entry_ids.add(entry.id)
                resolved.append((snapshot, entry))

            target_slugs = {slug for _, _, slug in target_keys}
            clashes = list(
                (
                    await session.scalars(
                        sa.select(ContentEntry).where(ContentEntry.slug.in_(target_slugs))
                    )
                ).all()
            )
            for clash in clashes:
                clash_key = (clash.collection_slug, clash.locale, clash.slug)
                if clash_key in target_keys and clash.id not in batch_entry_ids:
                    raise SnapshotRestoreError(
                        f"Cannot restore {clash.collection_slug}/{clash.slug!r} because "
                        "another entry already uses it."
                    )

            existing_ids = [entry.id for _, entry in resolved if entry is not None]
            tags_by_entry = await entry_tag_names_bulk(session, existing_ids)
            safety_batch_id = new_batch_id("restore")
            safety_entry_ids: list[int] = []

            parked = False
            old_addresses = {
                entry.id: public_address(entry) for _, entry in resolved if entry is not None
            }
            for snapshot, entry in resolved:
                if entry is None:
                    continue
                await record_snapshot(
                    session,
                    entry,
                    reason="before_restore",
                    note=f"Before restoring snapshot #{snapshot.id}",
                    batch_id=safety_batch_id,
                    author_id=actor_id,
                    max_snapshots=settings.max_snapshots_per_entry,
                    flush=False,
                    prune=False,
                    tag_names=tags_by_entry.get(entry.id, []),
                )
                safety_entry_ids.append(entry.id)
                if (
                    entry.collection_slug != snapshot.collection_slug
                    or entry.locale != snapshot.locale
                    or entry.slug != snapshot.slug
                ):
                    entry.slug = f"__park_{entry.id}_{secrets.token_hex(4)}"
                    parked = True
            if parked:
                await session.flush()

            restored_keys: list[str] = []
            changed: list[ContentEntry] = []
            for snapshot, entry in resolved:
                val_blocks, val_fields = validated[snapshot.id]
                if entry is not None:
                    _apply_fields_from_snapshot(entry, snapshot, val_blocks, val_fields)
                    await session.flush()
                    await sync_entry_tags(session, entry.id, snapshot.tags or [])
                    await remember_move(session, entry, old_addresses[entry.id])
                    restored_keys.append(f"{entry.collection_slug}/{entry.slug}")
                    changed.append(entry)
                else:
                    recreated = _build_entry_from_snapshot(
                        snapshot, val_blocks, val_fields, actor_id=actor_id
                    )
                    session.add(recreated)
                    await session.flush()
                    await sync_entry_tags(session, recreated.id, snapshot.tags or [])
                    restored_keys.append(f"{recreated.collection_slug}/{recreated.slug}")
                    changed.append(recreated)

            if safety_entry_ids and settings.max_snapshots_per_entry > 0:
                await prune_snapshots_for_entries(
                    session, safety_entry_ids, keep=settings.max_snapshots_per_entry
                )
            updates = [
                EntryUpdated(item.id, item.collection_slug, item.slug, item.title)
                for item in changed
            ]
            report = BatchRestoreReport(
                batch_id=clean_batch,
                restored=tuple(restored_keys),
                safety_batch_id=safety_batch_id if safety_entry_ids else None,
            )
    except UniqueViolationError as exc:
        raise SnapshotRestoreError(
            "Cannot restore batch because one of its slugs conflicts with another entry."
        ) from exc

    await bump_content_cache_generation()
    for update in updates:
        await emit(update)
    await emit(
        ContentSnapshotRestored(
            snapshot_id=None,
            batch_id=clean_batch,
            keys=report.restored,
            actor_id=actor_id,
        )
    )
    return report


def serialize_snapshot(snap: ContentSnapshot) -> dict[str, Any]:
    """Return a JSON-safe summary dictionary for Studio UI and Page Builder History tab."""
    return {
        "id": snap.id,
        "entry_id": snap.entry_id,
        "page_id": snap.entry_id,
        "batch_id": snap.batch_id,
        "reason": snap.reason,
        "reason_label": SNAPSHOT_REASON_LABELS.get(snap.reason, snap.reason),
        "note": snap.note,
        "collection_slug": snap.collection_slug,
        "title": snap.title,
        "slug": snap.slug,
        "locale": snap.locale,
        "body_format": snap.body_format,
        "status": snap.status,
        "block_count": len(snap.blocks or ()),
        "created_at": snap.created_at.isoformat() if snap.created_at else None,
    }


def _validate_snapshot_payload(
    snapshot: ContentSnapshot,
    settings: Settings,
    pages_settings: PagesSettings,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    collection = settings.collection(snapshot.collection_slug)
    if collection is None:
        raise SnapshotRestoreError(
            f"Collection {snapshot.collection_slug!r} is no longer configured."
        )
    cleaned_fields, field_errors = validate_custom_fields(collection, snapshot.fields or {})
    if field_errors:
        raise SnapshotRestoreError(
            f"Snapshot #{snapshot.id} has invalid custom fields: {', '.join(field_errors.values())}"
        )
    validated_blocks: list[dict[str, Any]] = []
    if snapshot.blocks:
        try:
            validated_blocks = validate_blocks(snapshot.blocks, registry=pages_settings.registry)
        except BlockValidationError as exc:
            raise SnapshotRestoreError(
                f"Snapshot #{snapshot.id} contains invalid blocks: {exc}"
            ) from exc
    return validated_blocks, cleaned_fields


async def _lock_target_entries(session: AsyncSession, snapshots: Sequence[ContentSnapshot]) -> None:
    """Lock every entry that ``_find_target_entry()`` can find for ``snapshots``.

    All rollbacks lock in the order of the ids, so that two of them never wait for each other.
    """
    entry_ids = {snapshot.entry_id for snapshot in snapshots if snapshot.entry_id is not None}
    addresses = [(snap.collection_slug, snap.locale, snap.slug) for snap in snapshots]
    address = sa.tuple_(ContentEntry.collection_slug, ContentEntry.locale, ContentEntry.slug)
    for some in batched(addresses, 500):  # databases limit the values of a statement
        entry_ids.update(await session.scalars(sa.select(ContentEntry.id).where(address.in_(some))))
    for some_ids in batched(sorted(entry_ids), 500):
        await session.execute(
            sa.select(ContentEntry.id)
            .where(ContentEntry.id.in_(some_ids))
            .order_by(ContentEntry.id)
            .with_for_update()
        )


async def _find_target_entry(
    session: AsyncSession,
    snapshot: ContentSnapshot,
) -> ContentEntry | None:
    if snapshot.entry_id is not None:
        found = await session.get(ContentEntry, snapshot.entry_id, with_for_update=True)
        if found is not None:
            return found
    return (
        await session.scalars(
            sa.select(ContentEntry)
            .where(
                ContentEntry.collection_slug == snapshot.collection_slug,
                ContentEntry.locale == snapshot.locale,
                ContentEntry.slug == snapshot.slug,
            )
            .with_for_update()
        )
    ).first()


def _deduplicate_batch_snapshots(snapshots: Sequence[ContentSnapshot]) -> list[ContentSnapshot]:
    seen: set[tuple[str, Any]] = set()
    unique: list[ContentSnapshot] = []
    for snap in snapshots:
        key: tuple[str, Any] = (
            ("id", snap.entry_id)
            if snap.entry_id is not None
            else ("slug", (snap.collection_slug, snap.locale, snap.slug))
        )
        if key not in seen:
            seen.add(key)
            unique.append(snap)
    return unique


def _publication_ahead(snapshot: ContentSnapshot) -> datetime | None:
    """Return when ``snapshot`` was to be published, unless that moment has passed."""
    at = snapshot.publish_at
    return at if at is not None and at > dates.now() else None


def _apply_fields_from_snapshot(
    entry: ContentEntry,
    snapshot: ContentSnapshot,
    validated_blocks: list[dict[str, Any]],
    validated_fields: dict[str, Any],
) -> None:
    entry.collection_slug = snapshot.collection_slug
    entry.title = snapshot.title
    entry.slug = snapshot.slug
    entry.locale = snapshot.locale
    entry.summary = snapshot.summary
    entry.body_format = snapshot.body_format
    entry.body_markdown = snapshot.body_markdown
    entry.blocks = validated_blocks
    entry.fields = validated_fields
    entry.cover_image = snapshot.cover_image
    # A restore never takes a live entry offline: a copy of a draft gives it back its text only.
    if not (entry.is_published and snapshot.status != "published"):
        entry.status = snapshot.status
        entry.published_at = snapshot.published_at
        entry.publish_at = _publication_ahead(snapshot)
    entry.author_name = snapshot.author_name
    entry.reading_minutes = snapshot.reading_minutes


def _build_entry_from_snapshot(
    snapshot: ContentSnapshot,
    validated_blocks: list[dict[str, Any]],
    validated_fields: dict[str, Any],
    *,
    actor_id: str | None,
) -> ContentEntry:
    return ContentEntry(
        collection_slug=snapshot.collection_slug,
        title=snapshot.title,
        slug=snapshot.slug,
        locale=snapshot.locale,
        summary=snapshot.summary,
        body_format=snapshot.body_format,
        body_markdown=snapshot.body_markdown,
        blocks=validated_blocks,
        fields=validated_fields,
        cover_image=snapshot.cover_image,
        status=snapshot.status,
        published_at=snapshot.published_at,
        publish_at=_publication_ahead(snapshot),
        author_id=actor_id or snapshot.author_id,
        author_name=snapshot.author_name,
        reading_minutes=snapshot.reading_minutes,
    )
