"""Frozen dataclasses and convenience factories for HTML <head> metadata."""

from __future__ import annotations

from dataclasses import dataclass

from karu.head.guard import guard_url

__all__ = [
    "Feed",
    "HeadConfig",
    "Icon",
    "Image",
    "Link",
    "Preload",
    "ThemeColor",
    "apple_touch_icon",
    "atom",
    "canonical_url",
    "rss",
]


@dataclass(frozen=True, slots=True)
class HeadConfig:
    """Application-level defaults for <head> rendering."""

    site_name: str = ""
    title_template: str = "{title} — {site}"
    default_description: str = ""
    default_image: str | None = None
    twitter_site: str | None = None
    default_icons: tuple[Icon, ...] = ()
    default_theme_colors: tuple[ThemeColor, ...] = ()


@dataclass(frozen=True, slots=True)
class ThemeColor:
    """Theme color meta descriptor with optional prefers-color-scheme media query."""

    color: str
    media: str | None = None


@dataclass(frozen=True, slots=True)
class Icon:
    """Favicon or apple-touch-icon <link> descriptor."""

    href: str
    sizes: str | None = None
    type: str | None = None
    rel: str = "icon"


@dataclass(frozen=True, slots=True)
class Preload:
    """Resource <link rel="preload"> descriptor."""

    href: str
    as_: str
    type: str | None = None
    crossorigin: str | None = None


@dataclass(frozen=True, slots=True)
class Feed:
    """Syndication feed <link rel="alternate"> descriptor."""

    href: str
    title: str = ""
    type: str = "application/rss+xml"


@dataclass(frozen=True, slots=True)
class Image:
    """OpenGraph preview image descriptor."""

    url: str
    alt: str = ""
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True, slots=True)
class Link:
    """Generic <link> descriptor (e.g. alternate hreflang, prev, next)."""

    rel: str
    href: str
    hreflang: str | None = None
    type: str | None = None


def apple_touch_icon(href: str, *, sizes: str = "180x180") -> Icon:
    """Create an apple-touch-icon descriptor."""
    return Icon(href=href, sizes=sizes, rel="apple-touch-icon")


def rss(href: str, *, title: str = "RSS Feed") -> Feed:
    """Create an RSS alternate feed descriptor."""
    return Feed(href=href, title=title, type="application/rss+xml")


def atom(href: str, *, title: str = "Atom Feed") -> Feed:
    """Create an Atom alternate feed descriptor."""
    return Feed(href=href, title=title, type="application/atom+xml")


def canonical_url(url: str) -> str:
    """Validate and return a safe canonical URL."""
    return guard_url(url)
