"""Checks shared by the options of jobs, schedules and queue middleware."""

from __future__ import annotations

import math
from typing import Any

__all__ = ["positive_seconds"]


def positive_seconds(name: str, value: Any) -> float:
    """Return ``value`` as a float, or raise ValueError unless it is a positive finite number."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be positive and finite, got {value!r}.")
    return float(value)
