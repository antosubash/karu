"""Lifecycle events dispatched through ``karu.event`` for host app integrations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from karu.event import dispatch


@dataclass(frozen=True, slots=True)
class PageSaved:
    """Fired after a page is created or updated."""

    page_id: int
    slug: str
    locale: str
    status: str
    version: int
    actor_id: str | None = None


@dataclass(frozen=True, slots=True)
class PagePublished:
    """Fired after a page is published or its staged draft changes are pushed live."""

    page_id: int
    slug: str
    locale: str
    actor_id: str | None = None
    scheduled: bool = False


@dataclass(frozen=True, slots=True)
class PageUnpublished:
    """Fired after a published page is returned to draft status."""

    page_id: int
    slug: str
    locale: str
    actor_id: str | None = None
    scheduled: bool = False


@dataclass(frozen=True, slots=True)
class PageDeleted:
    """Fired after a page is deleted (following its automatic pre-delete snapshot)."""

    page_id: int
    slug: str
    locale: str
    actor_id: str | None = None


@dataclass(frozen=True, slots=True)
class PagesImported:
    """Fired after a JSON bundle import completes."""

    created: tuple[str, ...]
    updated: tuple[str, ...]
    skipped: tuple[str, ...]
    batch_id: str | None = None
    actor_id: str | None = None


@dataclass(frozen=True, slots=True)
class SnapshotRestored:
    """Fired after a single snapshot or batch rollback restores page state."""

    snapshot_id: int | None
    batch_id: str | None
    slugs: tuple[str, ...]
    actor_id: str | None = None


@dataclass(frozen=True, slots=True)
class SyncedBlockSaved:
    """Fired after a reusable synced block is created, updated, or deleted."""

    synced_block_id: int
    slug: str
    action: str
    actor_id: str | None = None


@dataclass(frozen=True, slots=True)
class MenuSaved:
    """Fired after a navigation menu is created, updated, or deleted."""

    menu_id: int
    slug: str
    locale: str
    action: str
    actor_id: str | None = None


@dataclass(frozen=True, slots=True)
class ChromeSaved:
    """Fired after a header or footer region is created, updated, or deleted."""

    chrome_id: int
    kind: str
    slug: str
    locale: str
    action: str
    actor_id: str | None = None


@dataclass(frozen=True, slots=True)
class FormSubmitted:
    """Fired after a visitor submits a built-in ``form`` block on a published page."""

    submission_id: int
    page_id: int | None
    page_slug: str
    form_id: str
    data: Mapping[str, str]


async def emit(event: Any) -> None:  # noqa: ANN401
    """Dispatch a ``karu-pages`` lifecycle event on the active Karu app."""
    await dispatch(event)
