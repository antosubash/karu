"""Safe, zero-dependency Markdown-subset renderer for ``richtext`` page blocks.

Every input string is escaped before formatting tokens are converted to HTML, and
every link target is validated with ``safe_url()``, so raw HTML or ``javascript:``
links can never slip through.
"""

from __future__ import annotations

import re

from markupsafe import Markup, escape

from karu_pages.blocks import safe_url

_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
# An address can hold pairs of parentheses. The possessive "++" and the refused lone "(" keep the
# time in line with the length of the text.
_LINK_RE = re.compile(r"\[([^\[\]\n]+)\]\(((?:[^()\s]++|\([^()\s]*\))++)\)")
_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_HEADING_RE = re.compile(r"^(#{2,4})\s+(.+)$")
_UL_RE = re.compile(r"^[-*]\s+(.+)$")
_OL_RE = re.compile(r"^\d+\.\s+(.+)$")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")


_EXTERNAL_LINK_ATTRS = Markup(' target="_blank" rel="noopener noreferrer"')
_EMPTY_MARKUP = Markup("")
_CODE_MARK_RE = re.compile("\x00CODE([0-9]+)\x00")
_LINK_MARK_RE = re.compile("\x00LINK([0-9]+)\x00")


def render_inline(raw: str) -> Markup:
    """Escape ``raw`` and convert safe inline Markdown (code, links, bold, italic)."""
    raw = raw.replace("\x00", "")

    # Extract inline code spans first so markers inside backticks stay literal.
    code_placeholders: list[Markup] = []

    def _stash_code(match: re.Match[str]) -> str:
        idx = len(code_placeholders)
        code_placeholders.append(Markup("<code>{}</code>").format(match.group(1)))
        return f"\x00CODE{idx}\x00"

    working = _INLINE_CODE_RE.sub(_stash_code, raw)

    # Extract links before escaping so safe_url validates the unescaped URL cleanly.
    link_placeholders: list[Markup] = []

    def _stash_link(match: re.Match[str]) -> str:
        label_raw, url_raw = match.group(1), match.group(2)
        checked = safe_url(url_raw)
        idx = len(link_placeholders)
        if checked:
            rel = _EXTERNAL_LINK_ATTRS if checked.startswith("http") else _EMPTY_MARKUP
            link_placeholders.append(
                Markup('<a href="{}"{}>{}</a>').format(
                    checked,
                    rel,
                    _format_emphasis(label_raw),
                )
            )
        else:
            link_placeholders.append(_format_emphasis(label_raw))
        return f"\x00LINK{idx}\x00"

    working = _LINK_RE.sub(_stash_link, working)
    formatted = str(_format_emphasis(working))
    formatted = _LINK_MARK_RE.sub(lambda mark: str(link_placeholders[int(mark[1])]), formatted)
    formatted = _CODE_MARK_RE.sub(lambda mark: str(code_placeholders[int(mark[1])]), formatted)
    return Markup(formatted)  # noqa: S704 - pre-escaped via markupsafe.escape


def _format_emphasis(text: str) -> Markup:
    escaped = str(escape(text))
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)
    return Markup(escaped)  # noqa: S704 - pre-escaped via markupsafe.escape


def strip_inline(text: str) -> str:
    """Return ``text`` without the marks of inline Markdown, and with each link's address."""
    cleaned = _LINK_RE.sub(r"\1 (\2)", text)
    cleaned = _INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = _BOLD_RE.sub(r"\1", cleaned)
    return _ITALIC_RE.sub(r"\1", cleaned)


def render_richtext(text: str) -> Markup:
    """Render a safe Markdown subset into semantic HTML ``Markup``."""
    if not text or not text.strip():
        return Markup("")

    lines = text.replace("\r\n", "\n").split("\n")
    out: list[Markup] = []
    idx = 0
    total = len(lines)

    while idx < total:
        line = lines[idx].strip()
        if not line:
            idx += 1
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            tag = f"h{level}"
            out.append(Markup("<{0}>{1}</{0}>").format(tag, render_inline(heading_match.group(2))))
            idx += 1
            continue

        if _UL_RE.match(line):
            items: list[Markup] = []
            while idx < total:
                m = _UL_RE.match(lines[idx].strip())
                if not m:
                    break
                items.append(Markup("<li>{}</li>").format(render_inline(m.group(1))))
                idx += 1
            out.append(Markup("<ul>{}</ul>").format(Markup("").join(items)))
            continue

        if _OL_RE.match(line):
            items = []
            while idx < total:
                m = _OL_RE.match(lines[idx].strip())
                if not m:
                    break
                items.append(Markup("<li>{}</li>").format(render_inline(m.group(1))))
                idx += 1
            out.append(Markup("<ol>{}</ol>").format(Markup("").join(items)))
            continue

        if _QUOTE_RE.match(line):
            quote_lines: list[str] = []
            while idx < total:
                m = _QUOTE_RE.match(lines[idx].strip())
                if not m:
                    break
                if m.group(1):
                    quote_lines.append(m.group(1))
                idx += 1
            body = render_inline(" ".join(quote_lines))
            out.append(Markup("<blockquote><p>{}</p></blockquote>").format(body))
            continue

        para_lines: list[str] = []
        while idx < total:
            cur = lines[idx].strip()
            if (
                not cur
                or _HEADING_RE.match(cur)
                or _UL_RE.match(cur)
                or _OL_RE.match(cur)
                or _QUOTE_RE.match(cur)
            ):
                break
            para_lines.append(cur)
            idx += 1
        out.append(Markup("<p>{}</p>").format(render_inline(" ".join(para_lines))))

    return Markup("\n").join(out)
