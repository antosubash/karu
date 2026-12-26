"""Safe Markdown for entries and newsletters, and plain-text / reading-time helpers.

CommonMark with tables, read by ``markdown-it-py``. HTML written in the text is shown as text,
and every link and picture address is checked, so ``javascript:`` URLs can't get through.
"""

from __future__ import annotations

import itertools
import math
import re

from karu_pages.blocks import safe_url
from karu_pages.urls import on_app_url
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock, table
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from markupsafe import Markup

_WORD_RE = re.compile(r"\b\w+\b")
_LANGUAGE_RE = re.compile(r"[A-Za-z0-9_+-]+")
_PICTURE_PREFIXES = ("http://", "https://", "/")
_BOLD_RE = re.compile(r"(\*\*(?!\s)[^*\n]+(?<!\s)\*\*)")
_MAIL_STYLES = {
    # A mail keeps no style sheet, so each element carries its own. None of these names a side
    # or a text color: a mail can be right to left, and its card has its own ink.
    "link_open": "color:inherit;text-decoration:underline",
    "image": "max-width:100%;height:auto",
    "table_open": "border-collapse:collapse;max-width:100%;font-size:14px",
    # A table keeps its words whole, where the text around it breaks long addresses.
    "th_open": "border:1px solid rgba(128,128,128,0.45);padding:4px 6px;"
    "word-break:normal;overflow-wrap:break-word",
    "td_open": "border:1px solid rgba(128,128,128,0.45);padding:4px 6px;"
    "word-break:normal;overflow-wrap:break-word",
    "fence": "white-space:pre-wrap",
    "blockquote_open": "margin:16px 0;padding:4px 16px;border-radius:8px;"
    "background:rgba(128,128,128,0.12)",
}
_MAX_CELLS = 5000
"""Cells of all the tables of one text: a short line is padded to the width of its table."""
_LONG_WORD_RE = re.compile(r"\S{20}")


def _bounded_table(state: StateBlock, start: int, end: int, silent: bool) -> bool:
    """Read a table, unless the text's tables would get too many cells: then it stays text."""
    used = state.env.get("cells", 0)
    if used > _MAX_CELLS:
        return False
    before = len(state.tokens)
    found = table(state, start, end, silent)
    if found and not silent:
        used += sum(token.type in ("th_open", "td_open") for token in state.tokens[before:])
        state.env["cells"] = used
        if used > _MAX_CELLS:
            del state.tokens[before:]
            state.line = start
            return False
    return found


def _keep_bold(state: StateCore) -> None:
    """Make ``**Note:**text`` bold, which CommonMark leaves as it is.

    It is how one writes in Chinese or Japanese, and how text written before was shown.
    """
    for token in state.tokens:
        if token.type == "inline" and token.children:
            children: list[Token] = []
            autolink = False
            for child in token.children:
                if child.type in ("link_open", "link_close"):
                    # The text of <http://…> is the address itself.
                    autolink = child.type == "link_open" and child.markup == "autolink"
                children += [child] if autolink else _bold_parts(child)
            token.children = children


def _bold_parts(token: Token) -> list[Token]:
    if token.type != "text" or "**" not in token.content:
        return [token]
    parts: list[Token] = []
    for index, piece in enumerate(_BOLD_RE.split(token.content)):
        text = Token("text", "", 0)
        text.content = piece[2:-2] if index % 2 else piece
        if index % 2:
            parts += [Token("strong_open", "strong", 1), text, Token("strong_close", "strong", -1)]
        elif piece:
            parts.append(text)
    return parts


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
        if absolute:
            _style_for_mail(token)
    if absolute:
        _break_long_cells(state.tokens)


def _break_long_cells(tokens: list[Token]) -> None:
    """Let a cell with an address or another very long word break it.

    Only that cell: in every cell, a narrow table would break short words too.
    """
    for cell, text in itertools.pairwise(tokens):
        # What the reader sees: the address behind a link's words takes no room.
        shown = " ".join(child.content for child in text.children or [])
        if cell.type in ("th_open", "td_open") and _LONG_WORD_RE.search(shown):
            cell.attrSet("style", f"{cell.attrGet('style')};overflow-wrap:anywhere")


def _style_for_mail(token: Token) -> None:
    if style := _MAIL_STYLES.get(token.type):
        token.attrSet("style", style)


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
                alt.content = _plain_inline(token.children or [])
                kept.append(alt)
                continue
            token.attrSet("src", _on_site(url, absolute))
            token.attrSet("loading", "lazy")
        if absolute:
            _style_for_mail(token)
        kept.append(token)
    return kept


def _on_site(url: str, absolute: bool) -> str:
    return on_app_url(url) if absolute and url.startswith("/") else url


def _parser() -> MarkdownIt:
    options = {"html": False, "xhtmlOut": False, "maxNesting": 50}
    parser = MarkdownIt("commonmark", options).enable("table")
    parser.block.ruler.at("table", _bounded_table, {"alt": ["paragraph"]})
    # Indented text and a line of dashes below a paragraph stay text and a rule.
    parser.disable(["code", "lheading"])
    # Each use of a [name] repeats its whole address: a short text could fill the memory.
    parser.disable("reference")
    # Addresses stay as written; _make_safe checks each one.
    parser.validateLink = lambda url: True
    parser.normalizeLink = lambda url: url
    # Before escapes join the text, so that \*\* stays as typed.
    parser.core.ruler.before("text_join", "karu_bold", _keep_bold)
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


def strip_markdown(text: str, *, absolute: bool = False) -> str:
    """Return a clean plain-text version of ``text`` for emails, excerpts, and RSS.

    ``absolute`` is as in ``render_markdown``.
    """
    if not text:
        return ""
    out: list[str] = []
    cells = 0
    for token in _MARKDOWN.parse(text.replace("\x00", ""), {"absolute": absolute}):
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
        if token.type in ("text", "text_special", "code_inline"):
            out.append(token.content)
        elif token.type == "image":
            out.append(_plain_inline(token.children or []))
        elif token.type in ("softbreak", "hardbreak"):
            out.append("\n")
        elif token.type == "link_open":
            links.append(str(token.attrGet("href")))
        elif token.type == "link_close":
            out.append(f" ({links.pop()})")
    return "".join(out)
