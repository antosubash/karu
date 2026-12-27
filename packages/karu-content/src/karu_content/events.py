"""Domain events dispatched by ``karu-content`` so host apps can react cleanly."""

from __future__ import annotations

from dataclasses import dataclass

from karu import require_app


@dataclass(frozen=True, slots=True)
class EntryPublished:
    """Dispatched when an entry is published manually, on schedule, or via sync."""

    entry_id: int
    collection_slug: str
    slug: str
    title: str
    scheduled: bool = False


@dataclass(frozen=True, slots=True)
class EntryUnpublished:
    """Dispatched when a published entry is returned to draft."""

    entry_id: int
    collection_slug: str
    slug: str


@dataclass(frozen=True, slots=True)
class EntryUpdated:
    """Dispatched when a stored entry changes: a save in either editor, a sync or a restore.

    It may be a draft. ``title`` and ``slug`` are the new ones.
    """

    entry_id: int
    collection_slug: str
    slug: str
    title: str


@dataclass(frozen=True, slots=True)
class EntryDeleted:
    """Dispatched when an entry is deleted, in the studio or by ``content:sync --prune``."""

    entry_id: int
    collection_slug: str
    slug: str


@dataclass(frozen=True, slots=True)
class EntriesSynced:
    """Dispatched after ``content:sync`` finishes syncing Markdown files."""

    created: int
    updated: int
    skipped: int
    pruned: int


@dataclass(frozen=True, slots=True)
class SubscriberConfirmed:
    """Dispatched when a newsletter subscriber confirms their email address."""

    subscriber_id: int
    email: str


@dataclass(frozen=True, slots=True)
class SubscriberUnsubscribed:
    """Dispatched when a newsletter subscriber opts out."""

    subscriber_id: int
    email: str


@dataclass(frozen=True, slots=True)
class NewsletterSent:
    """Dispatched when a newsletter issue finishes sending to its recipients."""

    issue_id: int
    subject: str
    sent_count: int
    failed_count: int


@dataclass(frozen=True, slots=True)
class ContentSnapshotRestored:
    """Dispatched after a single snapshot or snapshot batch is restored."""

    snapshot_id: int | None
    batch_id: str | None
    keys: tuple[str, ...]
    actor_id: str | None = None


async def emit(event: object) -> None:
    """Dispatch ``event`` through the current app's event dispatcher."""
    await require_app("karu_content").events.dispatch(event)
