"""Per-App settings service for ``karu-content``."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from karu import App, Brand
from karu.auth import Ability
from karu.rate import Throttle

from karu_content.collections import Collection


@dataclass(frozen=True, slots=True)
class Settings:
    """Resolved package options stored once on each ``App``."""

    can_edit: Ability[Any]
    editor_path: str
    collections: tuple[Collection, ...]
    collections_by_slug: dict[str, Collection]
    content_dir: Path | None
    default_locale: str
    per_page: int
    feed_limit: int
    cache_ttl: int
    max_snapshots_per_entry: int
    enable_newsletter: bool
    newsletter_path: str
    require_double_opt_in: bool
    subscribe_throttle: Throttle | None
    from_email: str | None
    from_name: str
    brand: Brand | None

    def collection(self, slug: str) -> Collection | None:
        """Return the configured ``Collection`` for ``slug``, or ``None``."""
        return self.collections_by_slug.get(slug)

    def brand_of(self, app: App) -> Brand:
        """Return the brand of public pages, feeds and mails: the package's own, or the app's."""
        return (self.brand or app.brand).with_default_name(app.config.app.name)

    def site_name(self, app: App) -> str:
        """Return what the site calls itself."""
        return self.brand_of(app).name
