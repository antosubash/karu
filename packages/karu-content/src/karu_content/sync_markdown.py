"""Sync Markdown ``.md`` files with YAML or TOML frontmatter into ``content_entries``."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import sqlalchemy as sa
from karu import dates, db, services_of
from karu.db import UniqueViolationError
from karu.strings import slug as ascii_slug
from karu_pages import normalize_locale, normalize_slug
from karu_pages.blocks import is_valid_locale

from karu_content.caching import bump_content_cache_generation
from karu_content.collections import Collection, cover_image_url, validate_custom_fields
from karu_content.events import (
    EntriesSynced,
    EntryDeleted,
    EntryPublished,
    EntryUpdated,
    emit,
)
from karu_content.markdown import estimate_reading_minutes
from karu_content.models import ContentEntry, ContentEntryTag, ContentTag
from karu_content.redirects import public_address, remember_move
from karu_content.settings import Settings
from karu_content.urls import clean_slug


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


def _scan_markdown_files(
    root: Path, collection_slugs: tuple[str, ...]
) -> tuple[list[_ScannedFile], dict[str, str]]:
    """Read Markdown files from disk synchronously (run via ``asyncio.to_thread``).

    Also returns what is wrong with the files and directories that aren't read, by their path. It is
    empty for a link to a directory, which may have nothing to sync, such as one of images.
    """
    scanned: list[_ScannedFile] = []
    refused: dict[str, str] = {}
    if not root.is_dir():
        return [], {".": f"{root} is not a directory"}
    real_root = root.resolve()
    for col_slug in collection_slugs:
        for md_file in _markdown_files(root, root / col_slug, refused):
            rel_path = md_file.relative_to(root).as_posix()
            try:
                if not md_file.resolve(strict=True).is_relative_to(real_root):
                    refused[rel_path] = "links to a file outside the content directory"
                    continue
                raw = md_file.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                refused[rel_path] = "is not UTF-8"
                continue
            except OSError as exc:
                refused[rel_path] = f"can't be read ({exc.strerror})"
                continue
            except RuntimeError:  # Python 3.12, for a link that leads back to itself
                refused[rel_path] = "can't be read (a link to itself)"
                continue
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
    return scanned, refused


def _markdown_files(root: Path, directory: Path, refused: dict[str, str]) -> list[Path]:
    """Return the ``*.md`` files below ``directory``, and add to ``refused`` what isn't searched."""

    def cannot_read(exc: OSError) -> None:
        path = Path(exc.filename)
        if not isinstance(exc, FileNotFoundError) or path.is_symlink():
            refused[path.relative_to(root).as_posix()] = f"can't be read ({exc.strerror})"

    found: list[Path] = []
    for parent, _, names in directory.walk(on_error=cannot_read):
        for path in (parent / name for name in names):
            # Unlike the methods of Path, these never raise.
            if os.path.islink(path) and not os.path.isfile(path):
                problem = "is a link that leads to no file" if path.suffix == ".md" else ""
                refused[path.relative_to(root).as_posix()] = problem
            elif path.suffix == ".md":
                found.append(path)
    return sorted(found)


def _without_nul(value: Any) -> Any:  # noqa: ANN401 - any TOML value
    """Return ``value`` without NUL characters, which TOML can escape and PostgreSQL refuses."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {_without_nul(key): _without_nul(item) for key, item in value.items()}
    return [_without_nul(item) for item in value] if isinstance(value, list) else value


def parse_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    """Parse ``---`` (YAML subset) or ``+++`` (TOML) frontmatter from a Markdown document."""
    text = raw.replace("\r\n", "\n").replace("\x00", "")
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
        meta = _without_nul(tomllib.loads(block)) if is_toml else _parse_simple_yaml(block)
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
    if not raw:
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = raw if isinstance(raw, datetime) else datetime.fromisoformat(text)
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (ValueError, OverflowError):
        return None


_COMMAS_RE = re.compile("[,\u060c\u3001\uff0c]")  # Latin, Arabic and East Asian commas


def split_tags(raw: str) -> list[str]:
    """Split what was typed into a tags field, at commas of any script."""
    return [name.strip() for name in _COMMAS_RE.split(raw) if name.strip()]


def unusable_tags(names: list[str]) -> list[str]:
    """Return the names that no address can be made of, such as ``!!``."""
    return [name for name in names if not clean_slug(name, 100)]


async def find_tag(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    name: str,
) -> ContentTag | None:
    """Return the tag that ``name`` means, or ``None``."""
    wanted = clean_slug(name, 100)
    tag = (await session.scalars(sa.select(ContentTag).where(ContentTag.slug == wanted))).first()
    old = ascii_slug(name)[:100]
    if tag is not None or old in ("", wanted):
        return tag
    # Tags of 0.0.8 and earlier kept only the Latin part of a name in their slug.
    older = (await session.scalars(sa.select(ContentTag).where(ContentTag.slug == old))).first()
    if older is not None and older.name.casefold() == name[:80].casefold():
        return older
    return None


async def sync_entry_tags(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    entry_id: int,
    tag_names: list[str],
) -> None:
    """Replace the tag associations of ``entry_id`` with ``tag_names``, creating tags as needed."""
    await session.execute(sa.delete(ContentEntryTag).where(ContentEntryTag.entry_id == entry_id))
    seen: set[int] = set()
    for raw_name in tag_names:
        name = str(raw_name).strip()
        if not name:
            continue
        tag_slug = clean_slug(name, 100)
        if not tag_slug:
            continue
        tag = await find_tag(session, name)
        if tag is None:
            try:
                async with session.begin_nested():
                    tag = ContentTag(name=name[:80], slug=tag_slug)
                    session.add(tag)
                    await session.flush()
            except UniqueViolationError:
                tag = await find_tag(session, name)
                if tag is None:
                    continue
        if tag.id in seen:
            continue
        seen.add(tag.id)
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
    scanned, refused = await asyncio.to_thread(_scan_markdown_files, root, col_slugs)
    errors = [f"{rel_path}: {problem}" for rel_path, problem in refused.items() if problem]
    if not scanned and not prune:
        return SyncReport(errors=tuple(errors))

    created = 0
    updated = 0
    skipped = 0
    pruned = 0
    seen_paths = {item.rel_path for item in scanned} | refused.keys()

    def may_still_exist(source_path: str) -> bool:
        # Nobody knows what is in a directory that wasn't read.
        parents = (parent.as_posix() for parent in PurePosixPath(source_path).parents)
        return source_path in seen_paths or any(parent in refused for parent in parents)

    newly_published: list[EntryPublished] = []
    changes: list[EntryUpdated | EntryDeleted] = []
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
            # A language that 0.0.8 stored unchecked is reported, although the file is the same.
            if (
                existing is not None
                and existing.source_hash == item.digest
                and is_valid_locale(existing.locale)
            ):
                skipped += 1
                continue

            try:
                meta, body = parse_frontmatter(item.raw)
            except ValueError as exc:  # also a number that is too long
                errors.append(f"{item.rel_path}: invalid TOML frontmatter ({exc})")
                continue
            except RecursionError:
                errors.append(f"{item.rel_path}: lists in the frontmatter are nested too deeply")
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
                seen_paths=seen_paths,
                default_locale=settings.default_locale,
                now=now,
                errors=errors,
                newly_published=newly_published,
                changes=changes,
                sync_batch_id=sync_batch_id,
                max_snapshots=settings.max_snapshots_per_entry,
            )
            if res == "created":
                created += 1
            elif res == "updated":
                updated += 1
                snapshotted_any = True

        if prune:
            synced = await session.execute(
                sa.select(ContentEntry.id, ContentEntry.source_path)
                .where(ContentEntry.source_path.is_not(None))
                .order_by(ContentEntry.id)
            )
            gone = [
                entry_id for entry_id, path in synced.all() if path and not may_still_exist(path)
            ]
            for entry_id in gone:
                # Locked and read again, so that the snapshot has an edit made just now.
                row = await session.get(
                    ContentEntry, entry_id, with_for_update=True, populate_existing=True
                )
                if row is not None:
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
                    changes.append(EntryDeleted(row.id, row.collection_slug, row.slug))
                    await session.delete(row)
                    pruned += 1

        await session.flush()

    if created or updated or pruned:
        await bump_content_cache_generation()
    for ev in (*newly_published, *changes):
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


def _old_slug(raw: str) -> str:
    """Return the slug that a sync of 0.0.8 and earlier made: the Latin part of each segment."""
    # A slash with a space beside it was punctuation, not the start of a segment.
    spaced = " /" in raw or "/ " in raw
    parts = (ascii_slug(part.replace("_", "-")) for part in ([raw] if spaced else raw.split("/")))
    return "/".join(part for part in parts if part)[:160].strip("-/")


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
    seen_paths: set[str],
    default_locale: str,
    now: datetime,
    errors: list[str],
    newly_published: list[EntryPublished],
    changes: list[EntryUpdated | EntryDeleted],
    sync_batch_id: str,
    max_snapshots: int,
) -> str | None:
    title = str(meta.get("title") or stem.replace("-", " ").title()).strip()[:255]
    raw_slug = str(meta.get("slug") or stem).strip()
    new_slug = (normalize_slug(raw_slug) or normalize_slug(stem))[:180].rstrip("-/")
    if existing is not None and existing.slug == (_old_slug(raw_slug) or _old_slug(stem)):
        new_slug = existing.slug  # synced before other scripts were kept: the address stays
    if not new_slug:
        errors.append(f"{rel_path}: invalid slug")
        return None
    locale = normalize_locale(str(meta.get("locale") or default_locale), default=default_locale)
    if not is_valid_locale(locale):
        errors.append(f"{rel_path}: invalid locale {locale[:40]!r}")
        return None
    summary = str(meta.get("summary") or meta.get("description") or "").strip()
    cover_image = cover_image_url(meta.get("cover_image"))
    author_name = str(meta.get("author") or meta.get("author_name") or "").strip()[:160]
    status = "published" if str(meta.get("status") or "draft").lower() == "published" else "draft"
    published_at = _parse_datetime(meta.get("published_at"))
    publish_at = None if status == "published" else _parse_datetime(meta.get("publish_at"))
    if status == "published" and published_at is None:
        published_at = now

    fields_val = meta.get("fields")
    raw_fields: dict[str, Any] = fields_val if isinstance(fields_val, dict) else {}
    cleaned_fields, field_errors = validate_custom_fields(collection, raw_fields)
    if field_errors:
        problem = " ".join(field_errors.values())
        misplaced = [
            f.name for f in collection.fields if f.name in meta and f.name not in raw_fields
        ]
        if misplaced:
            problem += f" Move {', '.join(misplaced)} under `fields:`."
        errors.append(f"{rel_path}: {problem}")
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
                    ContentEntry.slug == new_slug,
                )
            )
        ).first()
        if (
            existing is not None
            and existing.source_path
            and existing.source_path != rel_path
            and existing.source_path in seen_paths
        ):
            errors.append(
                f"{rel_path}: slug {new_slug!r} ({locale}) collides with "
                f"another synced file ({existing.source_path})"
            )
            return None
    if existing is not None:
        # The snapshot below must hold what the studio saved until now.
        existing = await session.get(
            ContentEntry, existing.id, with_for_update=True, populate_existing=True
        )

    if existing is None:
        entry = ContentEntry(
            collection_slug=collection.slug,
            title=title,
            slug=new_slug,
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
                f"{rel_path}: slug {new_slug!r} ({locale}) collides with "
                f"an existing entry in {collection.slug!r}"
            )
            return None
        if status == "published":
            newly_published.append(EntryPublished(entry.id, collection.slug, new_slug, title))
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
            old_address = public_address(existing)
            existing.collection_slug = collection.slug
            existing.title = title
            existing.slug = new_slug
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
            await remember_move(session, existing, old_address)
            await sync_entry_tags(session, existing.id, tag_list)
    except UniqueViolationError:
        session.expire(existing)
        errors.append(
            f"{rel_path}: slug {new_slug!r} ({locale}) collides with "
            f"an existing entry in {collection.slug!r}"
        )
        return None
    if status == "published" and not was_published:
        newly_published.append(EntryPublished(existing.id, collection.slug, new_slug, title))
    changes.append(EntryUpdated(existing.id, collection.slug, new_slug, title))
    return "updated"
