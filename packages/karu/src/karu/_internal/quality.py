"""Read the ``q`` weights of ``Accept`` and ``Accept-Language`` headers."""

from __future__ import annotations

__all__ = ["split_quality"]


def split_quality(item: str) -> tuple[str, float, int]:
    """Split ``text/html;level=1;q=0.5`` into its value, its weight, and its other parameters."""
    value, *params = (part.strip() for part in item.split(";"))
    quality, others = 1.0, 0
    for param in params:
        name, equals, raw = param.partition("=")
        if not equals:
            continue
        if name.strip().lower() != "q":
            others += 1
            continue
        try:
            quality = float(raw)
        except ValueError:
            quality = 0.0
    return value, max(0.0, min(1.0, quality)), others
