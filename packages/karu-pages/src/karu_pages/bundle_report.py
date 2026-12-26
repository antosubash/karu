"""What a bundle import did, or would do."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class PageDiff:
    """Planned or applied change for one page inside an import bundle."""

    slug: str
    title: str
    action: str
    status: str
    block_count: int
    current_title: str | None = None
    current_status: str | None = None
    current_block_count: int | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable view of this page diff."""
        return {
            "slug": self.slug,
            "title": self.title,
            "action": self.action,
            "status": self.status,
            "block_count": self.block_count,
            "current_title": self.current_title,
            "current_status": self.current_status,
            "current_block_count": self.current_block_count,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class ImportReport:
    """Outcome of a dry-run preview or transactional bundle import."""

    dry_run: bool
    mode: str
    status_policy: str
    batch_id: str | None
    created: tuple[str, ...]
    updated: tuple[str, ...]
    unchanged: tuple[str, ...]
    skipped: tuple[str, ...]
    snapshots_created: int
    diffs: tuple[PageDiff, ...]
    synced_created: tuple[str, ...] = ()
    synced_updated: tuple[str, ...] = ()
    synced_skipped: tuple[str, ...] = ()
    synced_held: tuple[str, ...] = ()
    """New headers and footers, also in ``synced_skipped``, that an import as drafts left out
    because they would show on live pages at once."""
    synced_backups: tuple[str, ...] = ()
    """Copies of the synced sections as they were before this import overwrote them."""
    homepages: tuple[str, ...] = ()
    """Pages that become the homepage in place of another one."""
    media_added: int = 0
    media_reused: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable report for API responses."""
        return {
            "dry_run": self.dry_run,
            "mode": self.mode,
            "status_policy": self.status_policy,
            "batch_id": self.batch_id,
            "created": list(self.created),
            "updated": list(self.updated),
            "unchanged": list(self.unchanged),
            "skipped": list(self.skipped),
            "snapshots_created": self.snapshots_created,
            "diffs": [item.to_dict() for item in self.diffs],
            "synced_created": list(self.synced_created),
            "synced_updated": list(self.synced_updated),
            "synced_skipped": list(self.synced_skipped),
            "synced_held": list(self.synced_held),
            "synced_backups": list(self.synced_backups),
            "homepages": list(self.homepages),
            "media_added": self.media_added,
            "media_reused": self.media_reused,
        }
