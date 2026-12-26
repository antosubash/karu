"""Scheduled publishing runner for ``karu-content`` entries."""

from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa
from karu import dates, db

from karu_content.caching import bump_content_cache_generation
from karu_content.events import EntryPublished, emit
from karu_content.models import ContentEntry


@dataclass(frozen=True, slots=True)
class ScheduleReport:
    """Summary of entries promoted by a scheduled run."""

    published: tuple[str, ...]


async def run_scheduled_publications() -> ScheduleReport:
    """Publish every draft entry whose ``publish_at`` timestamp is due.

    Uses an atomic conditional ``UPDATE`` per entry so concurrent scheduler ticks never
    publish the same entry or emit duplicate ``EntryPublished`` events.
    """
    now = dates.now()
    published_events: list[EntryPublished] = []

    async with db.session() as session:
        due = list(
            (
                await session.scalars(
                    sa.select(ContentEntry).where(
                        ContentEntry.status == "draft",
                        ContentEntry.publish_at.is_not(None),
                        ContentEntry.publish_at <= now,
                    )
                )
            ).all()
        )
        for entry in due:
            claimed = await session.execute(
                sa.update(ContentEntry)
                .where(
                    ContentEntry.id == entry.id,
                    ContentEntry.status == "draft",
                    ContentEntry.publish_at.is_not(None),
                    ContentEntry.publish_at <= now,
                )
                .values(status="published", published_at=now, publish_at=None)
            )
            if (getattr(claimed, "rowcount", 0) or 0) == 1:
                published_events.append(
                    EntryPublished(
                        entry_id=entry.id,
                        collection_slug=entry.collection_slug,
                        slug=entry.slug,
                        title=entry.title,
                        scheduled=True,
                    )
                )
        if published_events:
            await session.flush()

    if published_events:
        await bump_content_cache_generation()
    for event in published_events:
        await emit(event)
    return ScheduleReport(
        published=tuple(f"{e.collection_slug}/{e.slug}" for e in published_events)
    )
