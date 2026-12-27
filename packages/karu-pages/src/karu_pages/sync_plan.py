"""What an import would do: which pages it creates, updates or leaves, and how it writes one."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from karu_pages.bundle_report import ImportReport, PageDiff
from karu_pages.models import Page


def written(
    pages: Sequence[Mapping[str, Any]],
    sections: Sequence[Mapping[str, Any]],
    chrome_and_menus: Sequence[Mapping[str, Any]],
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
        *chrome_and_menus,
    ]


def apply(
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


async def homepage_claims(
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
            live = effective_status(entry["status"], status_policy) == "published"
            claims = live and mode != "create_only"
            if claims:
                takeovers.add((entry["locale"], entry["slug"]))
        settled.append({**entry, "is_homepage": claims})
    return settled, takeovers


def with_takeovers(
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


async def load_existing_by_key(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    slugs: Sequence[str],
) -> dict[tuple[str, str], Page]:
    rows = list((await session.scalars(sa.select(Page).where(Page.slug.in_(slugs)))).all())
    return {(page.locale, page.slug): page for page in rows}


def effective_status(incoming: str, status_policy: str) -> str:
    return "draft" if status_policy == "draft" else incoming


def effective_published_at(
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


def plan_report(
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
        target_status = effective_status(entry["status"], status_policy)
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
