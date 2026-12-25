"""Escaped HTML and safe JSON-LD rendering helpers for karu.head."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from markupsafe import Markup, escape

from karu._internal.json import html_safe_json_dumps
from karu.head.guard import guard_head, guard_text, guard_url

__all__ = [
    "opt_text",
    "render_head_links",
    "render_head_social",
    "render_head_tags",
]


def _attrs(pairs: list[tuple[str, str | int | None]]) -> str:
    parts: list[str] = []
    for key, val in pairs:
        if val is None:
            continue
        safe_key = guard_head(key)
        safe_val = guard_head(str(val))
        parts.append(f'{safe_key}="{escape(safe_val)}"')
    return " ".join(parts)


def _meta(name_attr: str, key: str, content: str) -> str:
    pairs: list[tuple[str, str | int | None]] = [
        (name_attr, guard_text(key)),
        ("content", guard_text(content)),
    ]
    return f"<meta {_attrs(pairs)}>"


def _link_tag(pairs: list[tuple[str, str | int | None]]) -> str:
    return f"<link {_attrs(pairs)}>"


def opt_text(value: str | None) -> str | None:
    """Validate optional head text, mapping empty/None to None."""
    return guard_text(value) if value else None


def _nonce_attr(nonce_fn: Callable[[], str | None] | None) -> str:
    if nonce_fn is None:
        return ""
    nonce = nonce_fn()
    return f' nonce="{escape(guard_head(nonce))}"' if nonce else ""


def render_head_links(st: Any) -> list[str]:
    """Render canonical, generic, icon, feed, and preload <link> tags."""
    out: list[str] = []
    if st.canonical:
        out.append(_link_tag([("rel", "canonical"), ("href", guard_url(st.canonical))]))
    for lnk in st.links:
        out.append(
            _link_tag(
                [
                    ("rel", guard_text(lnk.rel)),
                    ("href", guard_url(lnk.href)),
                    ("hreflang", opt_text(lnk.hreflang)),
                    ("type", opt_text(lnk.type)),
                ]
            )
        )
    for ic in st.icons or st.config.default_icons:
        out.append(
            _link_tag(
                [
                    ("rel", guard_text(ic.rel)),
                    ("href", guard_url(ic.href)),
                    ("sizes", opt_text(ic.sizes)),
                    ("type", opt_text(ic.type)),
                ]
            )
        )
    for fd in st.feeds:
        out.append(
            _link_tag(
                [
                    ("rel", "alternate"),
                    ("type", guard_text(fd.type)),
                    ("title", opt_text(fd.title)),
                    ("href", guard_url(fd.href)),
                ]
            )
        )
    for pl in st.preloads:
        out.append(
            _link_tag(
                [
                    ("rel", "preload"),
                    ("href", guard_url(pl.href)),
                    ("as", guard_text(pl.as_)),
                    ("type", opt_text(pl.type)),
                    ("crossorigin", opt_text(pl.crossorigin)),
                ]
            )
        )
    return out


def render_head_social(st: Any, full_title: str | None, desc: str | None) -> list[str]:
    """Render OpenGraph and Twitter Card meta tags."""
    og_map: dict[str, str] = {}
    if full_title:
        og_map["og:title"] = full_title
    if desc:
        og_map["og:description"] = desc
    if st.canonical:
        og_map["og:url"] = st.canonical
    if st.image is not None:
        og_map["og:image"] = guard_url(st.image.url)
        if st.image.alt:
            og_map["og:image:alt"] = guard_text(st.image.alt)
        if st.image.width is not None:
            og_map["og:image:width"] = str(st.image.width)
        if st.image.height is not None:
            og_map["og:image:height"] = str(st.image.height)
    elif st.config.default_image:
        og_map["og:image"] = guard_url(st.config.default_image)
    for k, v in st.og:
        og_map[k] = v

    tags = [_meta("property", k, v) for k, v in og_map.items()]
    tw_map: dict[str, str] = {}
    if st.config.twitter_site:
        tw_map["twitter:site"] = guard_text(st.config.twitter_site)
    if st.twitter or "og:image" in og_map:
        tw_map["twitter:card"] = "summary_large_image" if "og:image" in og_map else "summary"
    for k, v in st.twitter:
        tw_map[k] = v
    tags.extend(_meta("name", k, v) for k, v in tw_map.items())
    return tags


def render_head_tags(st: Any, full_title: str | None) -> list[Markup]:
    """Render the configured head state as safe HTML, one element per item."""
    tags: list[str] = []
    if full_title is not None:
        tags.append(f"<title>{escape(guard_text(full_title))}</title>")
    default_desc = st.config.default_description or None
    desc = st.description if st.description is not None else default_desc
    if desc:
        tags.append(_meta("name", "description", desc))
    if st.robots:
        tags.append(_meta("name", "robots", st.robots))
    for tc in st.theme_colors or st.config.default_theme_colors:
        pairs: list[tuple[str, str | int | None]] = [
            ("name", "theme-color"),
            ("content", guard_text(tc.color)),
        ]
        if tc.media:
            pairs.append(("media", guard_text(tc.media)))
        tags.append(f"<meta {_attrs(pairs)}>")
    tags.extend(render_head_links(st))
    tags.extend(render_head_social(st, full_title, desc))
    nonce_attr = _nonce_attr(st.nonce_fn)
    for schema in st.json_ld:
        safe_json = html_safe_json_dumps(schema)
        tags.append(f'<script type="application/ld+json"{nonce_attr}>{safe_json}</script>')
    return [Markup(tag) for tag in tags]  # noqa: S704
