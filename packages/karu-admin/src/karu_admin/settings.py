"""What the handlers need, read once at startup."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from karu.auth import Ability
from karu.brand import Brand, ThemeStylesheet

from karu_admin.resources import Section


@dataclass(frozen=True, slots=True)
class AddedPages:
    """What the panel needs on each request about pages from ``AdminPackage(pages=...)``."""

    label: str
    can_view: Ability[Any]


@dataclass(frozen=True, slots=True)
class Settings:
    """Read it in a handler with ``services_of(Settings)``."""

    can_enter: Ability[Any]
    """Who may use the panel. It is asked on every request."""

    can_operate: Ability[Any]
    """Who may see and change what runs, such as the failed jobs."""

    sections: Mapping[str, Section]
    """The models that the panel shows, by the name in their address."""

    pages: Mapping[str, AddedPages]
    """The added pages, by name."""

    brand: Brand | None = None
    """Optional panel-specific brand overriding ``app.brand``."""

    stylesheet: ThemeStylesheet | None = None
    """Pre-rendered theme stylesheet when ``brand`` overrides ``app.brand``."""

    uses_default_access: bool = True
    """Whether ``can_enter`` is the default ``is_member`` rule (required for first-run setup)."""

    _long_columns: dict[tuple[str | None, str], frozenset[str]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def effective_brand(self, app_brand: Brand) -> Brand:
        """Return the panel's brand, falling back to ``app_brand`` and its name."""
        if self.brand is None:
            return app_brand
        return self.brand.with_default_name(app_brand.name)

    def stylesheet_url(self, app_stylesheet_url: str) -> str:
        """Return the panel's override stylesheet URL, or the app's default theme stylesheet."""
        return self.stylesheet.url if self.stylesheet is not None else app_stylesheet_url
