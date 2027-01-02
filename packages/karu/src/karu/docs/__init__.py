"""Bundled version-matched Markdown documentation for Karu."""

from __future__ import annotations

import re
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, entry_points, metadata
from importlib.resources import files
from importlib.resources.abc import Traversable

__all__ = [
    "ADDON_PACKAGES",
    "DocSearchHit",
    "docs_dir",
    "extract_doc_sections",
    "list_docs",
    "read_doc",
    "search_docs",
]

# The optional packages that come with Karu. The guide of each is its README, which an
# installed package carries in its metadata.
ADDON_PACKAGES = ("karu-contrib",)

_ATX_HEADING_RE = re.compile(r"^#{1,6}(?:\s|$)")
_ATX_HEADING_DETAIL_RE = re.compile(r"^(#{1,6})(?:\s+(.*?))?\s*$")
_CLOSING_HASHES_RE = re.compile(r"\s+#+\s*$")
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


def _is_safe_segment(segment: str) -> bool:
    return (
        bool(segment)
        and segment != "."
        and "/" not in segment
        and "\\" not in segment
        and ":" not in segment
        and ".." not in segment
        and "\x00" not in segment
    )


def _core_docs() -> tuple[str, ...]:
    return tuple(
        sorted(
            entry.name
            for entry in docs_dir().iterdir()
            if entry.is_file() and entry.name.endswith(".md")
        )
    )


def _load_entry_point_dir(ep: object) -> Traversable | None:
    try:
        load = getattr(ep, "load", None)
        if not callable(load):
            return None
        loaded = load()
        root = loaded() if callable(loaded) else loaded
        if hasattr(root, "is_dir") and hasattr(root, "iterdir") and root.is_dir():
            return root
    except Exception:
        return None
    return None


def _entry_point_docs() -> dict[str, Traversable]:
    """Discover ``*.md`` guides exposed via ``karu.docs`` entry points."""
    discovered: dict[str, Traversable] = {}
    for ep in entry_points(group="karu.docs"):
        if not _is_safe_segment(ep.name):
            continue
        root = _load_entry_point_dir(ep)
        if root is None:
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                is_md = entry.is_file() and entry.name.endswith(".md")
            except OSError:
                continue
            if is_md and _is_safe_segment(entry.name) and entry.name != ".md":
                discovered.setdefault(f"{ep.name}/{entry.name}", entry)
    return discovered


def list_docs() -> tuple[str, ...]:
    """Return sorted ``*.md`` filenames bundled in ``karu.docs`` and ``karu.docs`` entry points."""
    return tuple(sorted((*_core_docs(), *_entry_point_docs().keys())))


def _addon_guide(package: str) -> str | None:
    """The README of an installed add-on package, or ``None`` if it isn't installed."""
    try:
        return metadata(package).get("Description")
    except PackageNotFoundError:
        return None


def read_doc(name: str) -> str:
    """Read a guide by filename or ``<addon>/<filename>``.

    Takes a bundled guide (such as ``documentation.md``), an add-on guide discovered
    via a ``karu.docs`` entry point (such as ``karu-contrib/admin.md``), or the README
    guide of an installed add-on package (such as ``karu-contrib.md``).
    """
    if (
        not name
        or not name.endswith(".md")
        or "\\" in name
        or ":" in name
        or ".." in name
        or "\x00" in name
        or name.count("/") > 1
    ):
        raise ValueError(f"Invalid documentation filename: {name!r}.")
    if "/" in name:
        ep_name, filename = name.split("/", 1)
        if not _is_safe_segment(ep_name) or not _is_safe_segment(filename) or filename == ".md":
            raise ValueError(f"Invalid documentation filename: {name!r}.")
        target = _entry_point_docs().get(name)
        if target is None or not target.is_file():
            raise FileNotFoundError(f"Documentation file not found: {name!r}.")
        return target.read_text(encoding="utf-8")
    package = name.removesuffix(".md")
    if package in ADDON_PACKAGES:
        guide = _addon_guide(package)
        if guide is None:
            raise FileNotFoundError(f"{package} isn't installed. Add it with `uv add {package}`.")
        return guide
    if name not in _core_docs():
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

    Searches bundled guides, guides exposed via ``karu.docs`` entry points, and the
    README guides of installed add-on packages.
    """
    phrase = " ".join(query.strip().lower().split())
    if not phrase or limit <= 0:
        return []
    terms = phrase.split()
    scored: list[tuple[int, str, int, DocSearchHit]] = []

    core_root = docs_dir()
    guides: list[tuple[str, str]] = [
        (name, core_root.joinpath(name).read_text(encoding="utf-8")) for name in _core_docs()
    ]
    for doc_name, entry in sorted(_entry_point_docs().items()):
        try:
            guides.append((doc_name, entry.read_text(encoding="utf-8")))
        except OSError:
            continue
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


def extract_doc_sections(text: str, query: str) -> tuple[list[str], list[str]]:
    """Extract Markdown sections whose ATX heading matches ``query`` case-insensitively.

    Returns ``(sections, all_headings)`` where each section runs from its matching heading
    up to the next heading of equal or higher level. Nested headings already covered by a
    matched ancestor section are not duplicated.
    """
    needle = " ".join(query.strip().lower().split())
    lines = text.splitlines()
    headings: list[tuple[int, int, str]] = []
    in_fence = False
    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if _FENCE_RE.match(stripped):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _ATX_HEADING_DETAIL_RE.match(stripped)
        if match is not None:
            level = len(match.group(1))
            title = _CLOSING_HASHES_RE.sub("", match.group(2) or "").strip()
            if title:
                headings.append((idx, level, title))

    all_headings = [f"{'#' * level} {title}" for _, level, title in headings]
    if not needle:
        return [], all_headings

    sections: list[str] = []
    covered_until = -1
    for pos, (start, level, title) in enumerate(headings):
        if start < covered_until:
            continue
        if needle not in " ".join(title.lower().split()):
            continue
        end = len(lines)
        for next_start, next_level, _ in headings[pos + 1 :]:
            if next_level <= level:
                end = next_start
                break
        section_text = "\n".join(lines[start:end]).rstrip()
        if section_text:
            sections.append(section_text)
        covered_until = end

    return sections, all_headings
