"""Frozen brand identity and semantic design token dataclasses."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from karu.brand.css import (
    validate_color,
    validate_color_scheme,
    validate_font_stack,
    validate_radius,
)

if TYPE_CHECKING:
    from karu.head.models import Icon, ThemeColor

type ColorValue = str | ColorPair
type ColorScheme = Literal["light dark", "light", "dark"]

__all__ = [
    "Brand",
    "ColorPair",
    "ColorScheme",
    "ColorValue",
    "ThemeTokens",
]


@dataclass(frozen=True, slots=True)
class ColorPair:
    """Adaptive light and dark CSS color pair emitted via CSS ``light-dark()``."""

    light: str
    dark: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "light", validate_color(self.light, "light"))
        object.__setattr__(self, "dark", validate_color(self.dark, "dark"))


def _validate_color_value(value: ColorValue, field_name: str) -> ColorValue:
    if isinstance(value, ColorPair):
        return value
    if isinstance(value, str):
        return validate_color(value, field_name)
    raise TypeError(f"{field_name} must be a str or ColorPair, got {type(value).__name__}.")


@dataclass(frozen=True, slots=True)
class ThemeTokens:
    """Semantic design tokens exposed as ``--karu-*`` CSS custom properties.

    The defaults pass WCAG level AA in light and dark. ``contrast_problems()`` checks your own.
    ``field_border`` and ``accent_surface`` follow the other colors unless you set them.
    """

    bg: ColorValue = ColorPair("#f6f8f8", "#0e1517")
    surface: ColorValue = ColorPair("#ffffff", "#162023")
    surface_subtle: ColorValue = ColorPair("#ecf1f1", "#1e2a2e")
    border: ColorValue = ColorPair("#d5dfe0", "#2d3c41")
    ink: ColorValue = ColorPair("#10201f", "#e9f1f2")
    ink_muted: ColorValue = ColorPair("#4c5f61", "#9fb1b5")
    accent: ColorValue = ColorPair("#0b6072", "#6fc9dc")
    on_accent: ColorValue = ColorPair("#ffffff", "#06191e")
    danger: ColorValue = ColorPair("#b3202c", "#ff9490")
    danger_surface: ColorValue = ColorPair("#fdeeee", "#3a171a")
    radius: str = "0.625rem"
    font_sans: str = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'
    font_mono: str = "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace"
    color_scheme: ColorScheme = "light dark"
    on_danger: ColorValue = ColorPair("#ffffff", "#2b0a0c")
    success: ColorValue = ColorPair("#1c6b3a", "#7fd49b")
    success_surface: ColorValue = ColorPair("#e8f5ec", "#12301e")
    warning: ColorValue = ColorPair("#7a4a00", "#f0c36a")
    warning_surface: ColorValue = ColorPair("#fdf3dc", "#35280d")
    field_border: ColorValue | None = None
    accent_surface: ColorValue | None = None

    def __post_init__(self) -> None:
        for name in (
            "bg",
            "surface",
            "surface_subtle",
            "border",
            "ink",
            "ink_muted",
            "accent",
            "on_accent",
            "danger",
            "danger_surface",
            "on_danger",
            "success",
            "success_surface",
            "warning",
            "warning_surface",
        ):
            object.__setattr__(self, name, _validate_color_value(getattr(self, name), name))
        for name in ("field_border", "accent_surface"):
            if (value := getattr(self, name)) is not None:
                object.__setattr__(self, name, _validate_color_value(value, name))
        object.__setattr__(self, "radius", validate_radius(self.radius, "radius"))
        object.__setattr__(self, "font_sans", validate_font_stack(self.font_sans, "font_sans"))
        object.__setattr__(self, "font_mono", validate_font_stack(self.font_mono, "font_mono"))
        validate_color_scheme(self.color_scheme)


def _opt_url(value: str | None) -> str | None:
    if value is None:
        return None
    from karu.head.guard import guard_url

    return guard_url(value)


@dataclass(frozen=True, slots=True)
class Brand:
    """Application branding metadata and semantic theme tokens.

    Passed via ``Options(brand=Brand(...))`` or ``Options(brand=lambda cfg: Brand(...))``.
    """

    name: str = ""
    tagline: str = ""
    logo: str | None = None
    logo_dark: str | None = None
    favicon: str | None = None
    apple_touch_icon: str | None = None
    tokens: ThemeTokens = field(default_factory=ThemeTokens)

    def __post_init__(self) -> None:
        from karu.head.guard import guard_text

        object.__setattr__(self, "name", guard_text(self.name))
        object.__setattr__(self, "tagline", guard_text(self.tagline))
        object.__setattr__(self, "logo", _opt_url(self.logo))
        object.__setattr__(self, "logo_dark", _opt_url(self.logo_dark))
        object.__setattr__(self, "favicon", _opt_url(self.favicon))
        object.__setattr__(self, "apple_touch_icon", _opt_url(self.apple_touch_icon))
        if not isinstance(self.tokens, ThemeTokens):
            raise TypeError(f"tokens must be a ThemeTokens, got {type(self.tokens).__name__}.")

    def with_default_name(self, fallback: str) -> Brand:
        """Return a copy using ``fallback`` when ``name`` was left blank."""
        if self.name:
            return self
        from karu.head.guard import guard_text

        return replace(self, name=guard_text(fallback))

    @property
    def favicon_type(self) -> str | None:
        """Return ``'image/svg+xml'`` when ``favicon`` points to an SVG path, else ``None``."""
        if not self.favicon:
            return None
        from urllib.parse import urlsplit

        return "image/svg+xml" if urlsplit(self.favicon).path.lower().endswith(".svg") else None

    def public_dict(self) -> dict[str, Any]:
        """Return the public-safe identity subset suitable for Inertia shared props."""
        return {
            "name": self.name,
            "tagline": self.tagline,
            "logo": self.logo,
            "logo_dark": self.logo_dark,
            "favicon": self.favicon,
        }

    def theme_colors(self) -> tuple[ThemeColor, ...]:
        """Derive ``<meta name="theme-color">`` tags from ``tokens.bg`` and ``color_scheme``."""
        from karu.head.models import ThemeColor

        bg = self.tokens.bg
        if isinstance(bg, str):
            return (ThemeColor(color=bg),)
        if self.tokens.color_scheme == "light":
            return (ThemeColor(color=bg.light),)
        if self.tokens.color_scheme == "dark":
            return (ThemeColor(color=bg.dark),)
        return (
            ThemeColor(color=bg.light, media="(prefers-color-scheme: light)"),
            ThemeColor(color=bg.dark, media="(prefers-color-scheme: dark)"),
        )

    def icons(self) -> tuple[Icon, ...]:
        """Derive ``<link rel="icon">`` and ``apple-touch-icon`` descriptors."""
        from karu.head.models import Icon, apple_touch_icon

        items: list[Icon] = []
        if self.favicon:
            items.append(Icon(href=self.favicon, type=self.favicon_type))
        if self.apple_touch_icon:
            items.append(apple_touch_icon(self.apple_touch_icon))
        return tuple(items)
