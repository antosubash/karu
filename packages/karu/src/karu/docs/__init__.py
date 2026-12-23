"""Bundled version-matched Markdown documentation for Karu."""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable

__all__ = ["DocSearchHit", "docs_dir", "list_docs", "read_doc", "search_docs"]

_ATX_HEADING_RE = re.compile(r"^#{1,6}(?:\s|$)")
_FENCE_RE = re.compile(r"^(?:```|~~~)")


@dataclass(frozen=True, slots=True)
class DocSearchHit:
    """Single ranked search match inside a bundled Karu Markdown guide."""

    doc: str
    line_number: int
    heading: str
    snippet: str


def docs_dir() -> Traversable:
    """Return the package resource directory containing bundled Karu docs."""
    return files("karu.docs")


def list_docs() -> tuple[str, ...]:
    """Return sorted ``*.md`` filenames bundled in ``karu.docs``."""
    return tuple(
        sorted(
            entry.name
            for entry in docs_dir().iterdir()
            if entry.is_file() and entry.name.endswith(".md")
        )
    )


def read_doc(name: str) -> str:
    """Read a bundled Markdown guide by plain filename (e.g. ``documentation.md``)."""
    if (
        not name
        or not name.endswith(".md")
        or "/" in name
        or "\\" in name
        or ":" in name
        or ".." in name
        or "\x00" in name
    ):
        raise ValueError(f"Invalid documentation filename: {name!r}.")
    if name not in list_docs():
        raise FileNotFoundError(f"Documentation file not found: {name!r}.")
    target = docs_dir().joinpath(name)
    if not target.is_file():
        raise FileNotFoundError(f"Documentation file not found: {name!r}.")
    return target.read_text(encoding="utf-8")


def _truncate_snippet(line: str, max_len: int = 160) -> str:
    clean = " ".join(line.strip().split())
    if len(clean) <= max_len:
        return clean
    return f"{clean[: max_len - 1].rstrip()}…"


def search_docs(query: str, *, limit: int = 10) -> list[DocSearchHit]:
    """Case-insensitively search all bundled docs and return ranked ``DocSearchHit`` matches."""
    phrase = " ".join(query.strip().lower().split())
    if not phrase or limit <= 0:
        return []
    terms = phrase.split()
    scored: list[tuple[int, str, int, DocSearchHit]] = []

    base_dir = docs_dir()
    for doc_name in list_docs():
        text = base_dir.joinpath(doc_name).read_text(encoding="utf-8")
        current_heading = ""
        in_fence = False
        for lineno, raw_line in enumerate(text.splitlines(), start=1):
            stripped = raw_line.strip()
            if _FENCE_RE.match(stripped):
                in_fence = not in_fence
                continue
            is_heading = (not in_fence) and bool(_ATX_HEADING_RE.match(stripped))
            if is_heading:
                current_heading = stripped.lstrip("#").strip()
            if not stripped:
                continue

            lower_line = stripped.lower()
            lower_heading = current_heading.lower()
            score = 0
            if phrase in lower_line:
                score += 10 if is_heading else 6
            matched_line_terms = sum(1 for t in terms if t in lower_line)
            if matched_line_terms == len(terms):
                score += 4
            elif matched_line_terms > 0:
                score += matched_line_terms

            if score <= 0:
                continue
            if not is_heading and phrase in lower_heading:
                score += 2

            hit = DocSearchHit(
                doc=doc_name,
                line_number=lineno,
                heading=current_heading,
                snippet=_truncate_snippet(raw_line),
            )
            scored.append((score, doc_name, lineno, hit))

    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    return [item[3] for item in scored[:limit]]
