"""Validation of the durations that workflow operations accept."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import timedelta

__all__ = ["STEP_TIMEOUT", "duration_seconds", "parse_backoff", "positive_duration"]


#: So that a step that hangs fails, unless it is given more time.
STEP_TIMEOUT = timedelta(hours=1)


def duration_seconds(duration: timedelta | float, *, label: str) -> float:
    seconds = duration.total_seconds() if isinstance(duration, timedelta) else float(duration)
    if isinstance(duration, bool) or not math.isfinite(seconds) or seconds < 0.0:
        raise ValueError(f"{label} must be a non-negative finite duration (got {duration!r}).")
    return seconds


def positive_duration(ttl: timedelta | float, *, label: str) -> timedelta:
    seconds = duration_seconds(ttl, label=label)
    if seconds <= 0.0:
        raise ValueError(f"{label} must be positive (got {ttl!r}).")
    return timedelta(seconds=seconds)


def parse_backoff(
    backoff: float | timedelta | Sequence[float | timedelta] | None,
) -> tuple[float, ...]:
    if backoff is None:
        return ()
    if isinstance(backoff, (int, float, timedelta)):
        return (duration_seconds(backoff, label="step backoff"),)
    if isinstance(backoff, (str, bytes, bytearray)) or not isinstance(backoff, Sequence):
        raise TypeError(
            "Step backoff must be a duration or sequence of durations "
            f"(got {type(backoff).__name__})."
        )
    return tuple(duration_seconds(item, label="step backoff") for item in backoff)
