"""The tables of the package. Its Base is its own, so it works beside any app's models."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Self

import sqlalchemy as sa
from karu import orm
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(orm.Model, DeclarativeBase):
    """The base class of the package's models."""


class Page(orm.Timestamps, Base):
    """A visual page made of ordered, nestable component blocks."""

    __tablename__ = "pages"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str]
    slug: Mapped[str]
    locale: Mapped[str] = mapped_column(default="en")
    description: Mapped[str] = mapped_column(default="")
    og_image: Mapped[str] = mapped_column(default="")
    canonical_url: Mapped[str] = mapped_column(default="")
    noindex: Mapped[bool] = mapped_column(default=False)
    is_homepage: Mapped[bool] = mapped_column(default=False)
    header_slug: Mapped[str | None] = mapped_column(default=None)
    footer_slug: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(default="draft")
    blocks: Mapped[list[dict[str, Any]]] = mapped_column(orm.Json, default_factory=list)
    published_title: Mapped[str | None] = mapped_column(default=None)
    published_description: Mapped[str | None] = mapped_column(default=None)
    published_og_image: Mapped[str | None] = mapped_column(default=None)
    published_blocks: Mapped[list[dict[str, Any]] | None] = mapped_column(orm.Json, default=None)
    published_at: Mapped[datetime | None] = mapped_column(orm.UtcDateTime, default=None)
    publish_at: Mapped[datetime | None] = mapped_column(orm.UtcDateTime, default=None)
    unpublish_at: Mapped[datetime | None] = mapped_column(orm.UtcDateTime, default=None)
    version: Mapped[int] = mapped_column(default=1)
    author_id: Mapped[str | None] = mapped_column(default=None)

    @property
    def is_published(self) -> bool:
        """Return whether the page is publicly visible."""
        return self.status == "published"

    @property
    def live_title(self) -> str:
        """Return the publicly served title (published copy when present)."""
        if self.is_published and self.published_title is not None:
            return self.published_title
        return self.title

    @property
    def live_description(self) -> str:
        """Return the publicly served meta description (published copy when present)."""
        if self.is_published and self.published_description is not None:
            return self.published_description
        return self.description

    @property
    def live_og_image(self) -> str:
        """Return the publicly served OpenGraph image URL."""
        if self.is_published and self.published_og_image is not None:
            return self.published_og_image
        return self.og_image

    @property
    def live_blocks(self) -> list[dict[str, Any]]:
        """Return the publicly served block tree (published copy when present)."""
        if self.is_published and self.published_blocks is not None:
            return self.published_blocks
        return self.blocks or []

    @property
    def has_unpublished_changes(self) -> bool:
        """Return whether a published page has staged draft edits not yet pushed live."""
        if not self.is_published or self.published_blocks is None:
            return False
        return (
            self.title != (self.published_title if self.published_title is not None else self.title)
            or self.description
            != (
                self.published_description
                if self.published_description is not None
                else self.description
            )
            or self.og_image
            != (self.published_og_image if self.published_og_image is not None else self.og_image)
            or (self.blocks or []) != self.published_blocks
        )

    @classmethod
    def published(cls, *, locale: str | None = None) -> sa.Select[Self]:
        """Return a query scoped to publicly visible pages."""
        stmt = sa.select(cls).where(cls.status == "published")
        if locale is not None:
            stmt = stmt.where(cls.locale == locale)
        return stmt


class PageSnapshot(orm.Timestamps, Base):
    """A point-in-time snapshot of a page for automatic backup and rollback."""

    __tablename__ = "pages_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    title: Mapped[str]
    slug: Mapped[str]
    locale: Mapped[str] = mapped_column(default="en")
    page_id: Mapped[int | None] = mapped_column(default=None)
    batch_id: Mapped[str | None] = mapped_column(default=None)
    reason: Mapped[str] = mapped_column(default="manual")
    note: Mapped[str] = mapped_column(default="")
    description: Mapped[str] = mapped_column(default="")
    og_image: Mapped[str] = mapped_column(default="")
    noindex: Mapped[bool] = mapped_column(default=False)
    header_slug: Mapped[str | None] = mapped_column(default=None)
    footer_slug: Mapped[str | None] = mapped_column(default=None)
    status: Mapped[str] = mapped_column(default="draft")
    blocks: Mapped[list[dict[str, Any]]] = mapped_column(orm.Json, default_factory=list)
    published_at: Mapped[datetime | None] = mapped_column(orm.UtcDateTime, default=None)
    author_id: Mapped[str | None] = mapped_column(default=None)
    # What visitors saw. The title, description and image are set for every published page, which
    # tells a restore that the copy is known; the blocks only where they differ from the draft.
    published_title: Mapped[str | None] = mapped_column(default=None)
    published_description: Mapped[str | None] = mapped_column(default=None)
    published_og_image: Mapped[str | None] = mapped_column(default=None)
    published_blocks: Mapped[list[dict[str, Any]] | None] = mapped_column(orm.Json, default=None)


class PageRedirect(orm.Timestamps, Base):
    """A permanent/temporary redirect created when a published page changes its slug."""

    __tablename__ = "pages_redirects"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    from_slug: Mapped[str]
    to_slug: Mapped[str]
    locale: Mapped[str] = mapped_column(default="en")
    status_code: Mapped[int] = mapped_column(default=301)


class SyncedBlock(orm.Timestamps, Base):
    """A reusable block group that can be embedded across multiple pages by slug."""

    __tablename__ = "pages_synced_blocks"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    slug: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    blocks: Mapped[list[dict[str, Any]]] = mapped_column(orm.Json, default_factory=list)
    author_id: Mapped[str | None] = mapped_column(default=None)


class PageMenu(orm.Timestamps, Base):
    """A reusable, localized navigation menu referenced by navbars, footers, or SSR routes."""

    __tablename__ = "pages_menus"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    slug: Mapped[str]
    locale: Mapped[str] = mapped_column(default="en")
    description: Mapped[str] = mapped_column(default="")
    items: Mapped[list[dict[str, Any]]] = mapped_column(orm.Json, default_factory=list)
    author_id: Mapped[str | None] = mapped_column(default=None)


class SiteChrome(orm.Timestamps, Base):
    """A named header or footer region built from blocks and attached to public pages."""

    __tablename__ = "pages_chrome"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    kind: Mapped[str]
    name: Mapped[str]
    slug: Mapped[str]
    locale: Mapped[str] = mapped_column(default="en")
    description: Mapped[str] = mapped_column(default="")
    is_default: Mapped[bool] = mapped_column(default=False)
    blocks: Mapped[list[dict[str, Any]]] = mapped_column(orm.Json, default_factory=list)
    author_id: Mapped[str | None] = mapped_column(default=None)


class MediaAsset(orm.Timestamps, Base):
    """An uploaded image asset stored on a Karu storage disk."""

    __tablename__ = "pages_media"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    filename: Mapped[str]
    storage_path: Mapped[str]
    content_type: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(default=0)
    alt: Mapped[str] = mapped_column(default="")
    author_id: Mapped[str | None] = mapped_column(default=None)


class FormSubmission(orm.Timestamps, Base):
    """A submitted lead or contact form captured by a built-in ``form`` block."""

    __tablename__ = "pages_form_submissions"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    page_slug: Mapped[str]
    form_id: Mapped[str]
    page_id: Mapped[int | None] = mapped_column(default=None)
    data: Mapped[dict[str, Any]] = mapped_column(orm.Json, default_factory=dict)
