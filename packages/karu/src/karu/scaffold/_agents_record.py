"""The ``AGENTS.md`` that Karu last wrote, so that one nobody changed can be replaced."""

from __future__ import annotations

import hashlib
from pathlib import Path

__all__ = ["is_unchanged", "record_agents"]

_RECORD = ".agents/.karu-agents.sha256"


def _digest(content: bytes) -> str:
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def record_agents(root: Path, content: bytes | None = None) -> None:
    """Note that Karu wrote ``content``, by default what ``AGENTS.md`` holds now."""
    content = (root / "AGENTS.md").read_bytes() if content is None else content
    record = root / _RECORD
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f"{_digest(content)}\n", encoding="ascii")


def is_unchanged(root: Path) -> bool:
    """Whether ``AGENTS.md`` is still as Karu wrote it."""
    record = root / _RECORD
    if not record.is_file():
        return False
    return record.read_text(encoding="ascii").strip() == _digest((root / "AGENTS.md").read_bytes())
