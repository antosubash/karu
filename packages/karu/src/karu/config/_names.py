"""Driver and store names, compared in lower case everywhere."""

from __future__ import annotations

from typing import Any

__all__ = ["normalize_names"]


def normalize_names(config: Any, *fields: str) -> None:
    """Trim and lowercase name ``fields`` of a frozen config dataclass, from its __post_init__."""
    for name in fields:
        object.__setattr__(config, name, str(getattr(config, name)).strip().lower())
