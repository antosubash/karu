"""Bundled version-matched Markdown documentation for Karu."""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, metadata
from importlib.resources import files
from importlib.resources.abc import Traversable

__all__ = ["ADDON_PACKAGES", "DocSearchHit", "docs_dir", "list_docs", "read_doc", "search_docs"]

# The optional packages that come with Karu. The guide of each is its README, which an
# installed package carries in its metadata.
ADDON_PACKAGES = ("karu-admin", "karu-content", "karu-monitor", "karu-pages", "karu-teams")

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


def _addon_guide(package: str) -> str | None:
    """The README of an installed add-on package, or ``None`` if it isn't installed."""
    try:
        return metadata(package).get("Description")
    except PackageNotFoundError:
        return None


def read_doc(name: str) -> str:
    """Read a guide by plain filename.

    Takes a bundled guide, such as ``documentation.md``, or the guide of an installed
    add-on package, such as ``karu-content.md``.
    """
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
    package = name.removesuffix(".md")
    if package in ADDON_PACKAGES:
        guide = _addon_guide(package)
        if guide is None:
            raise FileNotFoundError(f"{package} isn't installed. Add it with `uv add {package}`.")
        return guide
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
    """Case-insensitively search the guides and return ranked ``DocSearchHit`` matches.

    Searches the bundled guides and those of the installed add-on packages.
    """
    phrase = " ".join(query.strip().lower().split())
    if not phrase or limit <= 0:
        return []
    terms = phrase.split()
    scored: list[tuple[int, str, int, DocSearchHit]] = []

    guides = [(name, read_doc(name)) for name in list_docs()]
    guides += [
        (f"{package}.md", guide)
        for package in ADDON_PACKAGES
        if (guide := _addon_guide(package)) is not None
    ]
    for doc_name, text in guides:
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
