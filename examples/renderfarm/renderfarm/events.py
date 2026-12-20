"""Domain events (JSON-friendly dataclasses so they can also drive *queued* listeners)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RenderCompleted:
    render_id: int
    checksum: str
    frames: int
