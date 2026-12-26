"""Safe, zero-dependency Markdown renderer and plain-text / reading-time helpers.

Every raw string is escaped before formatting tokens become HTML, and every link URL is
checked with ``safe_url()``, so raw HTML or ``javascript:`` URLs can never slip through.
"""

from __future__ import annotations

import math
import re

from karu_pages.richtext import render_inline, strip_inline
from markupsafe import Markup

_FENCE_RE = re.compile(r"^```([a-zA-Z0-9_+-]*)\s*$")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
_HR_RE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})\s*$")
_UL_RE = re.compile(r"^[-*]\s+(.+)$")
_OL_RE = re.compile(r"^\d+\.\s+(.+)$")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_WORD_RE = re.compile(r"\b\w+\b")


def estimate_reading_minutes(text: str) -> int:
    """Return estimated reading time in whole minutes (minimum 1) at ~220 WPM."""
    words = len(_WORD_RE.findall(text or ""))
    return max(1, math.ceil(words / 220))


def strip_markdown(text: str) -> str:
    """Return a clean plain-text version of ``text`` for emails, excerpts, and RSS."""
    if not text:
        return ""
    cleaned = re.sub(r"```[a-zA-Z0-9_+-]*\n?", "", text)
    cleaned = strip_inline(cleaned)
    cleaned = re.sub(r"(?m)^#{1,6}\s+", "", cleaned)
    cleaned = re.sub(r"(?m)^>\s?", "", cleaned)
    return cleaned.strip()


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
            out.append(Markup("<{0}>{1}</{0}>").format(tag, render_inline(heading.group(2))))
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
            out.append(
                Markup("<blockquote><p>{}</p></blockquote>").format(
                    render_inline(" ".join(quote_lines))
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
        out.append(Markup("<p>{}</p>").format(render_inline(" ".join(para_lines))))

    return Markup("\n").join(out)
