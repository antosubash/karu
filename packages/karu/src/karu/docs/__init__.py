"""Bundled version-matched Markdown documentation for Karu."""

from __future__ import annotations

from importlib.resources import files
from importlib.resources.abc import Traversable

__all__ = ["docs_dir", "list_docs", "read_doc"]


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
