"""Scheduled publishing runner for ``karu-content`` entries."""

from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa
from karu import dates, db

from karu_content.events import EntryPublished, emit
from karu_content.models import ContentEntry


@dataclass(frozen=True, slots=True)
class ScheduleReport:
    """Summary of entries promoted by a scheduled run."""

    published: tuple[str, ...]


async def run_scheduled_publications() -> ScheduleReport:
    """Publish every draft entry whose ``publish_at`` timestamp is due."""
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
            entry.status = "published"
            entry.published_at = now
            entry.publish_at = None
            published_events.append(
                EntryPublished(
                    entry_id=entry.id,
                    collection_slug=entry.collection_slug,
                    slug=entry.slug,
                    title=entry.title,
                    scheduled=True,
                )
            )
        if due:
            await session.flush()

    for event in published_events:
        await emit(event)
    return ScheduleReport(
        published=tuple(f"{e.collection_slug}/{e.slug}" for e in published_events)
    )
