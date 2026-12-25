"""Safe, zero-dependency Markdown renderer and plain-text / reading-time helpers.

Every raw string is escaped before formatting tokens become HTML, and every link URL is
checked with ``safe_url()``, so raw HTML or ``javascript:`` URLs can never slip through.
"""

from __future__ import annotations

import math
import re

from markupsafe import Markup, escape

from karu_content.collections import safe_url

_FENCE_RE = re.compile(r"^```([a-zA-Z0-9_+-]*)\s*$")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
_HR_RE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})\s*$")
_UL_RE = re.compile(r"^[-*]\s+(.+)$")
_OL_RE = re.compile(r"^\d+\.\s+(.+)$")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_LINK_RE = re.compile(r"\[([^\[\]\n]+)\]\(([^)\s]+)\)")
_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_WORD_RE = re.compile(r"\b\w+\b")

_EXTERNAL_ATTRS = Markup(' target="_blank" rel="noopener noreferrer"')
_EMPTY = Markup("")


def estimate_reading_minutes(text: str) -> int:
    """Return estimated reading time in whole minutes (minimum 1) at ~220 WPM."""
    words = len(_WORD_RE.findall(text or ""))
    return max(1, math.ceil(words / 220))


def strip_markdown(text: str) -> str:
    """Return a clean plain-text version of ``text`` for emails, excerpts, and RSS."""
    if not text:
        return ""
    cleaned = re.sub(r"```[a-zA-Z0-9_+-]*\n?", "", text)
    cleaned = _LINK_RE.sub(r"\1 (\2)", cleaned)
    cleaned = _INLINE_CODE_RE.sub(r"\1", cleaned)
    cleaned = _BOLD_RE.sub(r"\1", cleaned)
    cleaned = _ITALIC_RE.sub(r"\1", cleaned)
    cleaned = re.sub(r"(?m)^#{1,6}\s+", "", cleaned)
    cleaned = re.sub(r"(?m)^>\s?", "", cleaned)
    return cleaned.strip()


def _format_emphasis(text: str) -> Markup:
    escaped = str(escape(text))
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)
    return Markup(escaped)  # noqa: S704 - pre-escaped via markupsafe.escape


def _render_inline(raw: str) -> Markup:
    code_stash: list[Markup] = []

    def _stash_code(match: re.Match[str]) -> str:
        idx = len(code_stash)
        code_stash.append(Markup("<code>{}</code>").format(match.group(1)))
        return f"\x00CODE{idx}\x00"

    working = _INLINE_CODE_RE.sub(_stash_code, raw)
    link_stash: list[Markup] = []

    def _stash_link(match: re.Match[str]) -> str:
        label_raw, url_raw = match.group(1), match.group(2)
        checked = safe_url(url_raw)
        idx = len(link_stash)
        if checked:
            rel = _EXTERNAL_ATTRS if checked.startswith("http") else _EMPTY
            link_stash.append(
                Markup('<a href="{}"{}>{}</a>').format(checked, rel, _format_emphasis(label_raw))
            )
        else:
            link_stash.append(_format_emphasis(label_raw))
        return f"\x00LINK{idx}\x00"

    working = _LINK_RE.sub(_stash_link, working)
    formatted = str(_format_emphasis(working))
    for idx, link_html in enumerate(link_stash):
        formatted = formatted.replace(f"\x00LINK{idx}\x00", str(link_html))
    for idx, code_html in enumerate(code_stash):
        formatted = formatted.replace(f"\x00CODE{idx}\x00", str(code_html))
    return Markup(formatted)  # noqa: S704 - pre-escaped via markupsafe.escape


def render_markdown(text: str) -> Markup:
    """Render safe Markdown into semantic HTML ``Markup``."""
    if not text or not text.strip():
        return Markup("")

    lines = text.replace("\r\n", "\n").split("\n")
    out: list[Markup] = []
    idx = 0
    total = len(lines)

    while idx < total:
        raw_line = lines[idx]
        line = raw_line.strip()
        if not line:
            idx += 1
            continue

        fence = _FENCE_RE.match(line)
        if fence:
            lang = fence.group(1)
            idx += 1
            code_lines: list[str] = []
            while idx < total and not lines[idx].strip().startswith("```"):
                code_lines.append(lines[idx])
                idx += 1
            if idx < total:
                idx += 1
            code_body = "\n".join(code_lines)
            if lang:
                out.append(
                    Markup('<pre><code class="language-{}">{}</code></pre>').format(lang, code_body)
                )
            else:
                out.append(Markup("<pre><code>{}</code></pre>").format(code_body))
            continue

        if _HR_RE.match(line):
            out.append(Markup("<hr>"))
            idx += 1
            continue

        heading = _HEADING_RE.match(line)
        if heading:
            level = max(2, min(4, len(heading.group(1))))
            tag = f"h{level}"
            out.append(Markup("<{0}>{1}</{0}>").format(tag, _render_inline(heading.group(2))))
            idx += 1
            continue

        if _UL_RE.match(line):
            items: list[Markup] = []
            while idx < total:
                m = _UL_RE.match(lines[idx].strip())
                if not m:
                    break
                items.append(Markup("<li>{}</li>").format(_render_inline(m.group(1))))
                idx += 1
            out.append(Markup("<ul>{}</ul>").format(Markup("").join(items)))
            continue

        if _OL_RE.match(line):
            items = []
            while idx < total:
                m = _OL_RE.match(lines[idx].strip())
                if not m:
                    break
                items.append(Markup("<li>{}</li>").format(_render_inline(m.group(1))))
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
            out.append(
                Markup("<blockquote><p>{}</p></blockquote>").format(
                    _render_inline(" ".join(quote_lines))
                )
            )
            continue

        para_lines: list[str] = []
        while idx < total:
            cur = lines[idx].strip()
            if (
                not cur
                or _FENCE_RE.match(cur)
                or _HR_RE.match(cur)
                or _HEADING_RE.match(cur)
                or _UL_RE.match(cur)
                or _OL_RE.match(cur)
                or _QUOTE_RE.match(cur)
            ):
                break
            para_lines.append(cur)
            idx += 1
        out.append(Markup("<p>{}</p>").format(_render_inline(" ".join(para_lines))))

    return Markup("\n").join(out)
