"""Runtime configuration registered once as a per-app service."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from karu.auth import Ability
from karu.rate import Throttle

from karu_pages.builder import PageBuilder, Preset
from karu_pages.components import ComponentRegistry, VendorAsset

DEFAULT_ALLOWED_EMBED_HOSTS: tuple[str, ...] = (
    "www.youtube-nocookie.com",
    "www.youtube.com",
    "youtube.com",
    "youtu.be",
    "player.vimeo.com",
    "vimeo.com",
    "www.loom.com",
    "loom.com",
)


@dataclass(frozen=True, slots=True)
class Settings:
    """Shared settings for ``karu-pages`` inside a single Karu ``App``."""

    can_edit: Ability[Any]
    builder: PageBuilder
    editor_path: str
    public_path: str | None
    public_template: str
    max_snapshots_per_page: int = 50
    media_disk: str | None = None
    max_upload_bytes: int = 5 * 1024 * 1024
    cache_ttl: int = 300
    chrome_cache_ttl: int | None = None
    default_locale: str = "en"
    mount_homepage: bool = False
    enable_sitemap: bool = True
    allowed_embed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_EMBED_HOSTS
    per_page: int = 25
    form_throttle: Throttle | None = None
    form_notify: str | None = None

    @property
    def effective_chrome_cache_ttl(self) -> int:
        """Return TTL in seconds for cached menus, headers, and footers (``0`` disables)."""
        if self.chrome_cache_ttl is not None:
            return self.chrome_cache_ttl
        return max(self.cache_ttl, 3600) if self.cache_ttl > 0 else 0

    @property
    def registry(self) -> ComponentRegistry:
        """Return the finalized component registry across all packages and the app."""
        return self.builder.registry

    @property
    def stylesheets(self) -> tuple[VendorAsset, ...]:
        """Return all global + component stylesheets for the visual editor."""
        return self.builder.all_stylesheets()

    @property
    def scripts(self) -> tuple[VendorAsset, ...]:
        """Return all global + component client scripts for the visual editor."""
        return self.builder.all_scripts()

    def assets_for_blocks(
        self, blocks: Sequence[Any]
    ) -> tuple[tuple[VendorAsset, ...], tuple[VendorAsset, ...]]:
        """Return ``(stylesheets, scripts)`` required by the blocks on a specific page."""
        return self.builder.assets_for_blocks(blocks)

    def assets_for_types(
        self, block_types: Sequence[str] | set[str]
    ) -> tuple[tuple[VendorAsset, ...], tuple[VendorAsset, ...]]:
        """Return ``(stylesheets, scripts)`` required by rendered component types."""
        return self.builder.assets_for_types(block_types)

    @property
    def icons(self) -> dict[str, str]:
        """Return custom SVG path definitions for palette icons."""
        return self.builder.icons

    @property
    def presets(self) -> tuple[Preset, ...]:
        """Return all starter page presets in display order."""
        return self.builder.presets

    def get_preset(self, name: str) -> Preset | None:
        """Return a registered starter preset by machine name."""
        return self.builder.get_preset(name)
