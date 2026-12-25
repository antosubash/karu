"""Immutable HTML <head> builder with escaping guards and safe JSON-LD embedding."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from markupsafe import Markup

from karu.head.guard import guard_text, guard_url
from karu.head.models import (
    Feed,
    HeadConfig,
    Icon,
    Image,
    Link,
    Preload,
    ThemeColor,
    apple_touch_icon,
    atom,
    canonical_url,
    rss,
)
from karu.head.render import opt_text, render_head_tags
from karu.web.response import status_phrase

__all__ = [
    "Feed",
    "Head",
    "HeadConfig",
    "Icon",
    "Image",
    "Link",
    "Preload",
    "ThemeColor",
    "apple_touch_icon",
    "atom",
    "canonical_url",
    "error_page",
    "rss",
]


@dataclass(frozen=True, slots=True)
class _HeadState:
    config: HeadConfig
    nonce_fn: Callable[[], str | None] | None = None
    title: str | None = None
    title_raw: bool = False
    description: str | None = None
    canonical: str | None = None
    robots: str | None = None
    og: tuple[tuple[str, str], ...] = ()
    twitter: tuple[tuple[str, str], ...] = ()
    theme_colors: tuple[ThemeColor, ...] = ()
    icons: tuple[Icon, ...] = ()
    preloads: tuple[Preload, ...] = ()
    feeds: tuple[Feed, ...] = ()
    image: Image | None = None
    links: tuple[Link, ...] = ()
    json_ld: tuple[dict[str, Any], ...] = ()


class Head:
    """Immutable fluent HTML <head> tag builder."""

    __slots__ = ("_state",)

    def __init__(
        self,
        config: HeadConfig | None = None,
        *,
        nonce_fn: Callable[[], str | None] | None = None,
        _state: _HeadState | None = None,
    ) -> None:
        if _state is not None:
            self._state = _state
        else:
            self._state = _HeadState(
                config=config if config is not None else HeadConfig(),
                nonce_fn=nonce_fn,
            )

    def _with(self, **changes: Any) -> Head:
        return Head(_state=replace(self._state, **changes))

    def title(self, value: str, *, raw: bool = False) -> Head:
        return self._with(title=guard_text(value), title_raw=raw)

    def description(self, value: str) -> Head:
        return self._with(description=guard_text(value))

    def canonical(self, url: str) -> Head:
        return self._with(canonical=guard_url(url))

    def robots(self, directives: str) -> Head:
        return self._with(robots=guard_text(directives))

    def og(self, key: str, value: str) -> Head:
        norm = guard_text(key)
        prop = norm if norm.startswith("og:") else f"og:{norm}"
        val = guard_url(value) if prop in {"og:url", "og:image"} else guard_text(value)
        updated = (*((k, v) for k, v in self._state.og if k != prop), (prop, val))
        return self._with(og=updated)

    def twitter(self, key: str, value: str) -> Head:
        norm = guard_text(key)
        name = norm if norm.startswith("twitter:") else f"twitter:{norm}"
        val = guard_url(value) if name == "twitter:image" else guard_text(value)
        updated = (*((k, v) for k, v in self._state.twitter if k != name), (name, val))
        return self._with(twitter=updated)

    def theme_color(self, color: str | ThemeColor, *, media: str | None = None) -> Head:
        entry = (
            color
            if isinstance(color, ThemeColor)
            else ThemeColor(color=guard_text(color), media=opt_text(media))
        )
        return self._with(theme_colors=(*self._state.theme_colors, entry))

    def icon(
        self,
        icon: Icon | str,
        *,
        sizes: str | None = None,
        type: str | None = None,
        rel: str = "icon",
    ) -> Head:
        entry = icon if isinstance(icon, Icon) else Icon(href=icon, sizes=sizes, type=type, rel=rel)
        return self._with(icons=(*self._state.icons, entry))

    def preload(
        self,
        preload: Preload | str,
        *,
        as_: str | None = None,
        type: str | None = None,
        crossorigin: str | None = None,
    ) -> Head:
        if isinstance(preload, Preload):
            entry = preload
        else:
            if not as_:
                raise ValueError("Preload 'as_' attribute is required.")
            entry = Preload(href=preload, as_=as_, type=type, crossorigin=crossorigin)
        return self._with(preloads=(*self._state.preloads, entry))

    def feed(
        self,
        feed: Feed | str,
        *,
        title: str = "",
        type: str = "application/rss+xml",
    ) -> Head:
        entry = feed if isinstance(feed, Feed) else Feed(href=feed, title=title, type=type)
        return self._with(feeds=(*self._state.feeds, entry))

    def image(
        self,
        image: Image | str,
        *,
        alt: str = "",
        width: int | None = None,
        height: int | None = None,
    ) -> Head:
        entry = (
            image
            if isinstance(image, Image)
            else Image(url=guard_url(image), alt=guard_text(alt), width=width, height=height)
        )
        return self._with(image=entry)

    def link(
        self,
        rel: str | Link,
        href: str | None = None,
        *,
        hreflang: str | None = None,
        type: str | None = None,
    ) -> Head:
        if isinstance(rel, Link):
            entry = rel
        else:
            if href is None:
                raise ValueError("Link 'href' is required.")
            entry = Link(rel=rel, href=href, hreflang=hreflang, type=type)
        return self._with(links=(*self._state.links, entry))

    def paginated(self, paginator: Any, url_builder: Callable[[int], str]) -> Head:
        head = self
        prev_page = getattr(paginator, "previous_page", None)
        next_page = getattr(paginator, "next_page", None)
        if prev_page is not None:
            head = head.link("prev", guard_url(url_builder(prev_page)))
        if next_page is not None:
            head = head.link("next", guard_url(url_builder(next_page)))
        return head

    def json_ld(self, schema: Mapping[str, Any]) -> Head:
        return self._with(json_ld=(*self._state.json_ld, dict(schema)))

    def error(self, status: int, title: str | None = None) -> Head:
        label = guard_text(title) if title is not None else f"{status} {status_phrase(status)}"
        return self.title(label).robots("noindex, nofollow")

    def _resolved_title(self) -> str | None:
        st = self._state
        if st.title is not None:
            if not st.title_raw and st.config.site_name:
                site = guard_text(st.config.site_name)
                if st.title == site:
                    return site
                return st.config.title_template.format(
                    title=st.title,
                    site=site,
                )
            return st.title
        return guard_text(st.config.site_name) if st.config.site_name else None

    def tags(self) -> list[Markup]:
        """Render each element of the head on its own."""
        return render_head_tags(self._state, self._resolved_title())

    def render(self) -> Markup:
        """Render the whole head for a template."""
        return Markup("\n").join(self.tags())


def error_page(status: int, title: str | None = None, *, config: HeadConfig | None = None) -> Head:
    """Create a Head configured for an HTTP error page with noindex, nofollow."""
    return Head(config).error(status, title)
