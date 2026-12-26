"""Safe Markdown for entries and newsletters, and plain-text / reading-time helpers.

CommonMark with tables, read by ``markdown-it-py``. HTML written in the text is shown as text,
and every link and picture address is checked, so ``javascript:`` URLs can't get through.
"""

from __future__ import annotations

import math
import re

from karu_pages.blocks import safe_url
from karu_pages.urls import on_app_url
from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from markupsafe import Markup

_WORD_RE = re.compile(r"\b\w+\b")
_LANGUAGE_RE = re.compile(r"[A-Za-z0-9_+-]+")
_PICTURE_PREFIXES = ("http://", "https://", "/")


def _make_safe(state: StateCore) -> None:
    """Check addresses and drop what the pages' Content-Security-Policy would block."""
    absolute = bool(state.env.get("absolute"))
    for token in state.tokens:
        if token.type in ("heading_open", "heading_close"):
            # The page's title is the only h1.
            token.tag = f"h{max(2, min(4, int(token.tag[1:])))}"
        elif token.type in ("th_open", "td_open") and (style := token.attrGet("style")):
            token.attrs = {"align": str(style).removeprefix("text-align:")}
        elif token.type == "fence":
            words = token.info.split()
            token.info = words[0] if words and _LANGUAGE_RE.fullmatch(words[0]) else ""
        elif token.type == "inline" and token.children:
            token.children = _safe_inline(token.children, absolute)


def _safe_inline(tokens: list[Token], absolute: bool) -> list[Token]:
    kept: list[Token] = []
    dropped_links: list[bool] = []  # one entry for every link that is open
    for token in tokens:
        if token.type == "link_open":
            url = safe_url(str(token.attrGet("href") or ""))
            dropped_links.append(not url)
            if not url:
                continue
            token.attrSet("href", _on_site(url, absolute))
            if url.startswith("http"):
                token.attrSet("target", "_blank")
                token.attrSet("rel", "noopener noreferrer")
        elif token.type == "link_close":
            if dropped_links.pop():
                continue
        elif token.type == "image":
            url = safe_url(str(token.attrGet("src") or ""))
            if not url or not url.lower().startswith(_PICTURE_PREFIXES):
                alt = Token("text", "", 0)
                alt.content = token.content
                kept.append(alt)
                continue
            token.attrSet("src", _on_site(url, absolute))
            token.attrSet("loading", "lazy")
            if absolute:  # a mail has no stylesheet of ours
                token.attrSet("style", "max-width:100%;height:auto")
        kept.append(token)
    return kept


def _on_site(url: str, absolute: bool) -> str:
    return on_app_url(url) if absolute and url.startswith("/") else url


def _parser() -> MarkdownIt:
    parser = MarkdownIt("commonmark", {"html": False, "xhtmlOut": False}).enable("table")
    # Indented text and a line of dashes below a paragraph stay text and a rule.
    parser.disable(["code", "lheading"])
    # Addresses stay as written; _make_safe checks each one.
    parser.validateLink = lambda url: True
    parser.normalizeLink = lambda url: url
    parser.core.ruler.push("karu_safe", _make_safe)
    return parser


_MARKDOWN = _parser()
"""Holds rules only: every text is parsed with a state of its own."""


def estimate_reading_minutes(text: str) -> int:
    """Return estimated reading time in whole minutes (minimum 1) at ~220 WPM."""
    words = len(_WORD_RE.findall(text or ""))
    return max(1, math.ceil(words / 220))


def render_markdown(text: str, *, absolute: bool = False) -> Markup:
    """Render safe Markdown into semantic HTML ``Markup``.

    With ``absolute``, for a mail, addresses on this site start with ``APP_URL``.
    """
    if not text or not text.strip():
        return Markup("")
    html = _MARKDOWN.render(text.replace("\x00", ""), {"absolute": absolute})
    return Markup(html.rstrip("\n"))  # noqa: S704 - HTML in the text is escaped by the parser


def strip_markdown(text: str) -> str:
    """Return a clean plain-text version of ``text`` for emails, excerpts, and RSS."""
    if not text:
        return ""
    out: list[str] = []
    cells = 0
    for token in _MARKDOWN.parse(text.replace("\x00", ""), {}):
        if token.type == "inline":
            out.append(_plain_inline(token.children or []))
        elif token.type == "fence":
            out.append(token.content + "\n")
        elif token.type == "list_item_open":
            out.append(f"{token.info}{token.markup} " if token.info else "- ")
        elif token.type == "tr_open":
            cells = 0
        elif token.type in ("th_open", "td_open"):
            out.append(" | " if cells else "")
            cells += 1
        elif token.type == "tr_close" or (token.type == "paragraph_close" and token.hidden):
            out.append("\n")
        elif token.type in ("paragraph_close", "heading_close", "table_close"):
            out.append("\n\n")
    return re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()


def _plain_inline(tokens: list[Token]) -> str:
    out: list[str] = []
    links: list[str] = []
    for token in tokens:
        if token.type in ("text", "code_inline", "image"):
            out.append(token.content)
        elif token.type in ("softbreak", "hardbreak"):
            out.append("\n")
        elif token.type == "link_open":
            links.append(str(token.attrGet("href")))
        elif token.type == "link_close":
            out.append(f" ({links.pop()})")
    return "".join(out)
