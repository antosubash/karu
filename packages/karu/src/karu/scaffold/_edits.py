"""Changes to files of an app that was just written, for what ``karu new`` adds on top."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

__all__ = ["Edit", "apply_edits"]


class Edit(NamedTuple):
    """Put ``new`` where the file at ``path`` says ``old``."""

    path: str
    old: str
    new: str


def apply_edits(target: Path, edits: Iterable[Edit]) -> None:
    """Make each edit in the app at ``target``, and fail if its place isn't there exactly once."""
    for edit in edits:
        path = target / edit.path
        text = path.read_text(encoding="utf-8")
        if text.count(edit.old) != 1:
            raise RuntimeError(f"The template of {edit.path} changed: update what edits it.")
        path.write_text(text.replace(edit.old, edit.new), encoding="utf-8")
