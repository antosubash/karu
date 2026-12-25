"""Scheduled publish and unpublish runner plus CLI command."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from karu import dates, db, services_of
from karu.console import ConsoleContext

from karu_pages.caching import forget_page_cache
from karu_pages.events import PagePublished, PageUnpublished, emit
from karu_pages.models import Page
from karu_pages.settings import Settings
from karu_pages.snapshots import prune_snapshots_for_pages, record_snapshot

# `schedule:work` runs the pages every minute: a date passed longer ago than this was missed.
OVERDUE_AFTER = timedelta(minutes=2)


def format_instant(moment: datetime | None) -> str:
    """Write ``moment`` in UTC for the editor, which shows it in its reader's own time."""
    return "" if moment is None else moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:00Z")


def is_overdue(moment: datetime) -> bool:
    """Return whether a scheduled date passed without the scheduled run acting on it."""
    return dates.now() - moment > OVERDUE_AFTER


@dataclass(frozen=True, slots=True)
class ScheduleReport:
    """Summary of pages promoted or unpublished by a scheduled run."""

    published: tuple[str, ...]
    unpublished: tuple[str, ...]


async def run_scheduled_publications() -> ScheduleReport:
    """Publish due ``publish_at`` pages and unpublish due ``unpublish_at`` pages.

    When both ``publish_at`` and ``unpublish_at`` are due on the same page, the later
    timestamp takes precedence. Snapshots are pruned after flushing to honor retention caps.
    """
    now = dates.now()
    cap = services_of(Settings).max_snapshots_per_page
    published_events: list[PagePublished] = []
    unpublished_events: list[PageUnpublished] = []
    cache_targets: list[tuple[str, str]] = []
    snapshotted_ids: list[int] = []

    async with db.session() as session:
        due_pages = list(
            (
                await session.scalars(
                    sa.select(Page).where(
                        sa.or_(
                            sa.and_(Page.publish_at.is_not(None), Page.publish_at <= now),
                            sa.and_(Page.unpublish_at.is_not(None), Page.unpublish_at <= now),
                        )
                    )
                )
            ).all()
        )

        for page in due_pages:
            pub_due = page.publish_at is not None and page.publish_at <= now
            unpub_due = page.unpublish_at is not None and page.unpublish_at <= now

            if pub_due and unpub_due:
                assert_pub = (
                    page.publish_at is not None
                    and page.unpublish_at is not None
                    and page.publish_at >= page.unpublish_at
                )
                if assert_pub:
                    unpub_due = False
                    page.unpublish_at = None
                else:
                    pub_due = False
                    page.publish_at = None

            if pub_due:
                await record_snapshot(
                    session,
                    page,
                    reason="before_publish",
                    note="Scheduled publish",
                    max_snapshots=cap,
                    flush=False,
                    prune=False,
                )
                snapshotted_ids.append(page.id)
                page.status = "published"
                page.published_at = now
                page.published_title = page.title
                page.published_description = page.description
                page.published_og_image = page.og_image
                page.published_blocks = copy.deepcopy(page.blocks or [])
                page.publish_at = None
                page.version = (page.version or 1) + 1
                published_events.append(
                    PagePublished(page.id, page.slug, page.locale, scheduled=True)
                )
                cache_targets.append((page.slug, page.locale))
            elif unpub_due:
                if page.status == "published":
                    await record_snapshot(
                        session,
                        page,
                        reason="before_unpublish",
                        note="Scheduled unpublish",
                        max_snapshots=cap,
                        flush=False,
                        prune=False,
                    )
                    snapshotted_ids.append(page.id)
                    page.status = "draft"
                    page.published_title = None
                    page.published_description = None
                    page.published_og_image = None
                    page.published_blocks = None
                    page.version = (page.version or 1) + 1
                    unpublished_events.append(
                        PageUnpublished(page.id, page.slug, page.locale, scheduled=True)
                    )
                    cache_targets.append((page.slug, page.locale))
                page.unpublish_at = None

        await session.flush()
        if snapshotted_ids and cap > 0:
            await prune_snapshots_for_pages(session, snapshotted_ids, keep=cap)

    for slug, loc in cache_targets:
        await forget_page_cache(slug, loc)
    if cache_targets:
        from karu_pages.chrome_cache import bump_chrome_cache_generation

        await bump_chrome_cache_generation()
    for ev in published_events:
        await emit(ev)
    for ev in unpublished_events:
        await emit(ev)

    return ScheduleReport(
        published=tuple(ev.slug for ev in published_events),
        unpublished=tuple(ev.slug for ev in unpublished_events),
    )


class ScheduleRunPagesCommand:
    """Process any due scheduled page publications and unpublications."""

    name = "pages:schedule-run"
    description = "Publish or unpublish pages whose scheduled timestamp has arrived."

    async def handle(self, c: ConsoleContext) -> int:
        report = await run_scheduled_publications()
        if not report.published and not report.unpublished:
            c.info("No scheduled page actions due.")
            return 0
        if report.published:
            c.info(f"Published: {', '.join(report.published)}")
        if report.unpublished:
            c.info(f"Unpublished: {', '.join(report.unpublished)}")
        return 0
