"""The synced sections of a bundle: which ones an export needs, and how an import writes them."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

import sqlalchemy as sa

from karu_pages.blocks import normalize_slug
from karu_pages.bundle_report import ImportReport
from karu_pages.chrome import REGIONS, is_region, region_slugs
from karu_pages.models import SyncedBlock


def sections_used(
    content: Sequence[Mapping[str, Any]], sections: Sequence[SyncedBlock]
) -> list[SyncedBlock]:
    """Return the synced sections ``content`` shows, also through other sections."""
    by_slug = {item.slug: item for item in sections}
    used: set[str] = set()
    pending: list[Any] = [content]
    # The site header and footer show on every page, without being named in one.
    for locale in {str(page["locale"]) for page in content}:
        for region in REGIONS:
            slug = next((s for s in region_slugs(region, locale) if s in by_slug), None)
            if slug is not None and slug not in used:
                used.add(slug)
                pending.append(by_slug[slug].blocks)
    while pending:
        value = pending.pop()
        if isinstance(value, Mapping):
            if value.get("type") == "synced-block":
                props = value.get("props")
                raw = props.get("synced_slug") if isinstance(props, Mapping) else None
                slug = normalize_slug(str(raw or ""))
                if slug in by_slug and slug not in used:
                    used.add(slug)
                    pending.append(by_slug[slug].blocks)
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return [item for item in sections if item.slug in used]


async def sync_sections(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    entries: Sequence[Mapping[str, Any]],
    report: ImportReport,
    *,
    mode: str,
    status_policy: str,
    batch: str,
    actor_id: str | None,
    saved: list[tuple[SyncedBlock, str]] | None = None,
) -> ImportReport:
    """Create or update the synced sections, and add them to ``report``.

    A synced section has no draft or snapshots: what an import overwrites is first kept as a
    copy, and an import as drafts changes no section that is already live. ``saved`` gets
    each section written here, with ``"created"`` or ``"updated"``.
    """
    stmt = sa.select(SyncedBlock).where(SyncedBlock.slug.in_([item["slug"] for item in entries]))
    existing = {item.slug: item for item in (await session.scalars(stmt)).all()}
    created: list[str] = []
    updated: list[str] = []
    skipped: list[str] = []
    held: list[str] = []
    written: list[tuple[SyncedBlock, str]] = []
    backups: list[str] = []
    for entry in entries:
        slug = entry["slug"]
        current = existing.get(slug)
        if current is None:
            # A header or footer shows on every page at once, so it can't wait as a draft.
            shows_at_once = status_policy == "draft" and is_region(slug)
            if mode == "update_only" or shows_at_once:
                skipped.append(slug)
                if mode != "update_only":
                    held.append(slug)
                continue
            created.append(slug)
            if not report.dry_run:
                section = SyncedBlock(**entry, author_id=actor_id)
                session.add(section)
                written.append((section, "created"))
            continue
        same = (current.name, current.description, current.blocks or []) == (
            entry["name"],
            entry["description"],
            entry["blocks"],
        )
        if same:
            continue
        if mode == "create_only" or status_policy == "draft":
            skipped.append(slug)
            continue
        updated.append(slug)
        if not report.dry_run:
            suffix = f"-before-{batch}-{current.id}".replace("_", "-")
            copy_slug = f"{slug[: 160 - len(suffix)]}{suffix}"
            backup = SyncedBlock(
                name=f"{current.name[:100]} (before import {batch})",
                slug=copy_slug,
                description=current.description,
                blocks=copy.deepcopy(current.blocks or []),
                author_id=actor_id,
            )
            session.add(backup)
            written += [(backup, "created"), (current, "updated")]
            backups.append(copy_slug)
            current.name = entry["name"]
            current.description = entry["description"]
            current.blocks = entry["blocks"]
    if saved is not None:
        saved.extend(written)
    return replace(
        report,
        synced_created=tuple(created),
        synced_updated=tuple(updated),
        synced_skipped=tuple(skipped),
        synced_held=tuple(held),
        synced_backups=tuple(backups),
    )
