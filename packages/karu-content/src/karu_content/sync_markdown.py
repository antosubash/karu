"""Sync Markdown ``.md`` files with YAML or TOML frontmatter into ``content_entries``."""

from __future__ import annotations

import asyncio
import hashlib
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from karu import dates, db, services_of
from karu.db import UniqueViolationError
from karu.strings import slug as slugify
from karu_pages import normalize_locale, normalize_slug

from karu_content.caching import bump_content_cache_generation
from karu_content.collections import Collection, safe_url, validate_custom_fields
from karu_content.events import EntriesSynced, EntryPublished, emit
from karu_content.markdown import estimate_reading_minutes
from karu_content.models import ContentEntry, ContentEntryTag, ContentTag
from karu_content.settings import Settings


@dataclass(frozen=True, slots=True)
class SyncReport:
    """Counts of entries created, updated, skipped, or pruned by ``sync_markdown_dir``."""

    created: int = 0
    updated: int = 0
    skipped: int = 0
    pruned: int = 0
    errors: tuple[str, ...] = ()
    batch_id: str | None = None


@dataclass(frozen=True, slots=True)
class _ScannedFile:
    collection_slug: str
    rel_path: str
    stem: str
    raw: str
    digest: str


def _scan_markdown_files(root: Path, collection_slugs: tuple[str, ...]) -> list[_ScannedFile]:
    """Read Markdown files from disk synchronously (run via ``asyncio.to_thread``)."""
    if not root.exists():
        return []
    scanned: list[_ScannedFile] = []
    for col_slug in collection_slugs:
        col_dir = root / col_slug
        if not col_dir.is_dir():
            continue
        for md_file in sorted(col_dir.rglob("*.md")):
            rel_path = md_file.relative_to(root).as_posix()
            raw = md_file.read_text(encoding="utf-8")
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            scanned.append(
                _ScannedFile(
                    collection_slug=col_slug,
                    rel_path=rel_path,
                    stem=md_file.stem,
                    raw=raw,
                    digest=digest,
                )
            )
    return scanned


def parse_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    """Parse ``---`` (YAML subset) or ``+++`` (TOML) frontmatter from a Markdown document."""
    text = raw.replace("\r\n", "\n")
    for delim, is_toml in (("+++", True), ("---", False)):
        prefix = f"{delim}\n"
        if not text.startswith(prefix):
            continue
        end = text.find(f"\n{delim}\n", len(prefix))
        if end != -1:
            block, rest = text[len(prefix) : end], text[end + len(delim) + 2 :].lstrip("\n")
        elif text.endswith(f"\n{delim}"):
            block, rest = text[len(prefix) : -len(delim) - 1], ""
        else:
            continue
        meta = dict(tomllib.loads(block)) if is_toml else _parse_simple_yaml(block)
        return meta, rest
    return {}, text


def _parse_yaml_scalar(value: str) -> object:
    val = value.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    lower = val.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in ("null", "none", "~"):
        return None
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(item) for item in inner.split(",") if item.strip()]
    return val


def _parse_simple_yaml(block: str) -> dict[str, Any]:
    """Parse a clean YAML frontmatter subset (scalars, inline/indented lists, nested maps)."""
    result: dict[str, Any] = {}
    current_key: str | None = None
    for raw_line in block.split("\n"):
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        stripped = raw_line.strip()
        if indent > 0 and current_key is not None:
            if stripped.startswith("- "):
                existing = result.get(current_key)
                if not isinstance(existing, list):
                    existing = []
                    result[current_key] = existing
                existing.append(_parse_yaml_scalar(stripped[2:]))
                continue
            if ":" in stripped:
                sub_k, _, sub_v = stripped.partition(":")
                existing = result.get(current_key)
                if not isinstance(existing, dict):
                    existing = {}
                    result[current_key] = existing
                existing[sub_k.strip()] = _parse_yaml_scalar(sub_v)
                continue
        if ":" in stripped:
            key, _, val = stripped.partition(":")
            clean_key = key.strip()
            clean_val = val.strip()
            current_key = clean_key
            result[clean_key] = _parse_yaml_scalar(clean_val) if clean_val else {}
    return result


def _parse_datetime(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.astimezone(UTC) if raw.tzinfo else raw.replace(tzinfo=UTC)
    if not raw:
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


async def sync_entry_tags(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    entry_id: int,
    tag_names: list[str],
) -> None:
    """Replace the tag associations of ``entry_id`` with ``tag_names``, creating tags as needed."""
    await session.execute(sa.delete(ContentEntryTag).where(ContentEntryTag.entry_id == entry_id))
    seen_slugs: set[str] = set()
    for raw_name in tag_names:
        name = str(raw_name).strip()
        if not name:
            continue
        tag_slug = slugify(name)[:100]
        if not tag_slug or tag_slug in seen_slugs:
            continue
        seen_slugs.add(tag_slug)
        tag = (
            await session.scalars(sa.select(ContentTag).where(ContentTag.slug == tag_slug))
        ).first()
        if tag is None:
            try:
                async with session.begin_nested():
                    tag = ContentTag(name=name[:80], slug=tag_slug)
                    session.add(tag)
                    await session.flush()
            except UniqueViolationError:
                tag = (
                    await session.scalars(sa.select(ContentTag).where(ContentTag.slug == tag_slug))
                ).first()
                if tag is None:
                    continue
        session.add(ContentEntryTag(entry_id=entry_id, tag_id=tag.id))


async def sync_markdown_dir(
    directory: Path | None = None,
    *,
    prune: bool = False,
) -> SyncReport:
    """Sync ``<dir>/<collection_slug>/*.md`` files into ``content_entries``.

    Filesystem scanning and reads run off the event loop via ``asyncio.to_thread`` before
    opening a database transaction. Unchanged files (by SHA-256) are skipped.
    """
    settings = services_of(Settings)
    root = directory if directory is not None else settings.content_dir
    if root is None:
        return SyncReport()

    col_slugs = tuple(c.slug for c in settings.collections)
    scanned = await asyncio.to_thread(_scan_markdown_files, root, col_slugs)
    if not scanned and not prune:
        return SyncReport()

    created = 0
    updated = 0
    skipped = 0
    pruned = 0
    errors: list[str] = []
    seen_paths: set[str] = {item.rel_path for item in scanned}
    newly_published: list[EntryPublished] = []
    now = dates.now()

    from karu_content.snapshots import detach_entry_snapshots, new_batch_id, record_snapshot

    sync_batch_id = new_batch_id("sync")
    snapshotted_any = False

    async with db.session() as session:
        for item in scanned:
            collection = settings.collection(item.collection_slug)
            if collection is None:
                continue
            existing = (
                await session.scalars(
                    sa.select(ContentEntry).where(ContentEntry.source_path == item.rel_path)
                )
            ).first()
            if existing is not None and existing.source_hash == item.digest:
                skipped += 1
                continue

            try:
                meta, body = parse_frontmatter(item.raw)
            except tomllib.TOMLDecodeError as exc:
                errors.append(f"{item.rel_path}: invalid TOML frontmatter ({exc})")
                continue

            res = await _upsert_markdown_entry(
                session,
                collection=collection,
                rel_path=item.rel_path,
                digest=item.digest,
                stem=item.stem,
                meta=meta,
                body=body,
                existing=existing,
                default_locale=settings.default_locale,
                now=now,
                errors=errors,
                newly_published=newly_published,
                sync_batch_id=sync_batch_id,
                max_snapshots=settings.max_snapshots_per_entry,
            )
            if res == "created":
                created += 1
            elif res == "updated":
                updated += 1
                snapshotted_any = True

        if prune:
            synced_rows = list(
                (
                    await session.scalars(
                        sa.select(ContentEntry).where(ContentEntry.source_path.is_not(None))
                    )
                ).all()
            )
            for row in synced_rows:
                if row.source_path not in seen_paths:
                    await detach_entry_snapshots(session, row.id)
                    await record_snapshot(
                        session,
                        row,
                        reason="before_sync",
                        note=f"Auto-snapshot before pruning {row.source_path}",
                        batch_id=sync_batch_id,
                        max_snapshots=settings.max_snapshots_per_entry,
                        detach_entry=True,
                    )
                    snapshotted_any = True
                    await session.delete(row)
                    pruned += 1

        await session.flush()

    if created or updated or pruned:
        await bump_content_cache_generation()
    for ev in newly_published:
        await emit(ev)
    await emit(EntriesSynced(created=created, updated=updated, skipped=skipped, pruned=pruned))
    return SyncReport(
        created=created,
        updated=updated,
        skipped=skipped,
        pruned=pruned,
        errors=tuple(errors),
        batch_id=sync_batch_id if snapshotted_any else None,
    )


async def _upsert_markdown_entry(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    *,
    collection: Collection,
    rel_path: str,
    digest: str,
    stem: str,
    meta: dict[str, Any],
    body: str,
    existing: ContentEntry | None,
    default_locale: str,
    now: datetime,
    errors: list[str],
    newly_published: list[EntryPublished],
    sync_batch_id: str,
    max_snapshots: int,
) -> str | None:
    title = str(meta.get("title") or stem.replace("-", " ").title()).strip()[:255]
    raw_slug = str(meta.get("slug") or stem).strip()
    clean_slug = (normalize_slug(raw_slug) or normalize_slug(stem))[:180]
    if not clean_slug:
        errors.append(f"{rel_path}: invalid slug")
        return None
    locale = normalize_locale(str(meta.get("locale") or default_locale), default=default_locale)
    summary = str(meta.get("summary") or meta.get("description") or "").strip()
    cover_image = safe_url(str(meta.get("cover_image") or "")) or ""
    author_name = str(meta.get("author") or meta.get("author_name") or "").strip()[:160]
    status = "published" if str(meta.get("status") or "draft").lower() == "published" else "draft"
    published_at = _parse_datetime(meta.get("published_at"))
    publish_at = _parse_datetime(meta.get("publish_at"))
    if status == "published" and published_at is None:
        published_at = now

    fields_val = meta.get("fields")
    raw_fields: dict[str, Any] = fields_val if isinstance(fields_val, dict) else {}
    cleaned_fields, field_errors = validate_custom_fields(collection, raw_fields)
    if field_errors:
        errors.append(f"{rel_path}: {', '.join(field_errors.values())}")
        return None

    reading_minutes = estimate_reading_minutes(body)
    raw_tags = meta.get("tags")
    tag_list = (
        [str(t) for t in raw_tags]
        if isinstance(raw_tags, list)
        else ([str(raw_tags)] if raw_tags else [])
    )

    if existing is None:
        existing = (
            await session.scalars(
                sa.select(ContentEntry).where(
                    ContentEntry.collection_slug == collection.slug,
                    ContentEntry.locale == locale,
                    ContentEntry.slug == clean_slug,
                )
            )
        ).first()

    if existing is None:
        entry = ContentEntry(
            collection_slug=collection.slug,
            title=title,
            slug=clean_slug,
            locale=locale,
            summary=summary,
            body_format="markdown",
            body_markdown=body,
            blocks=[],
            fields=cleaned_fields,
            cover_image=cover_image,
            status=status,
            published_at=published_at,
            publish_at=publish_at,
            source_path=rel_path,
            source_hash=digest,
            author_name=author_name,
            reading_minutes=reading_minutes,
        )
        try:
            async with session.begin_nested():
                session.add(entry)
                await session.flush()
                await sync_entry_tags(session, entry.id, tag_list)
        except UniqueViolationError:
            errors.append(
                f"{rel_path}: slug {clean_slug!r} ({locale}) collides with "
                f"an existing entry in {collection.slug!r}"
            )
            return None
        if status == "published":
            newly_published.append(EntryPublished(entry.id, collection.slug, clean_slug, title))
        return "created"

    from karu_content.snapshots import record_snapshot

    was_published = existing.status == "published"
    try:
        async with session.begin_nested():
            await record_snapshot(
                session,
                existing,
                reason="before_sync",
                note=f"Auto-snapshot before syncing {rel_path}",
                batch_id=sync_batch_id,
                max_snapshots=max_snapshots,
            )
            existing.collection_slug = collection.slug
            existing.title = title
            existing.slug = clean_slug
            existing.locale = locale
            existing.summary = summary
            existing.body_format = "markdown"
            existing.body_markdown = body
            existing.fields = cleaned_fields
            existing.cover_image = cover_image
            existing.status = status
            existing.published_at = published_at or existing.published_at
            existing.publish_at = publish_at
            existing.source_path = rel_path
            existing.source_hash = digest
            existing.author_name = author_name
            existing.reading_minutes = reading_minutes
            await session.flush()
            await sync_entry_tags(session, existing.id, tag_list)
    except UniqueViolationError:
        session.expire(existing)
        errors.append(
            f"{rel_path}: slug {clean_slug!r} ({locale}) collides with "
            f"an existing entry in {collection.slug!r}"
        )
        return None
    if status == "published" and not was_published:
        newly_published.append(EntryPublished(existing.id, collection.slug, clean_slug, title))
    return "updated"
