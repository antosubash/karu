"""Internal cron parsing, predicate evaluation, and lock-key helpers for karu.schedule."""

from __future__ import annotations

import hashlib
import inspect
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any

__all__ = [
    "eval_predicate",
    "lock_key_for",
    "normalize_day",
    "parse_hhmm",
    "require_croniter",
]

_HHMM_RE = re.compile(r"^(?P<h>\d{1,2}):(?P<m>\d{2})$")
_WEEKDAYS: dict[str, int] = {
    "sun": 0,
    "sunday": 0,
    "mon": 1,
    "monday": 1,
    "tue": 2,
    "tuesday": 2,
    "wed": 3,
    "wednesday": 3,
    "thu": 4,
    "thursday": 4,
    "fri": 5,
    "friday": 5,
    "sat": 6,
    "saturday": 6,
}


def require_croniter() -> Any:
    """Lazy-import croniter so karu without [schedule] still imports cleanly."""
    try:
        from croniter import croniter
    except ImportError as exc:
        raise RuntimeError(
            "croniter is required for karu.schedule; install with `pip install karu[schedule]`."
        ) from exc
    return croniter


def parse_hhmm(value: str) -> tuple[int, int]:
    """Parse an HH:MM string into validated (hour, minute) integers."""
    match = _HHMM_RE.match(value.strip())
    if not match:
        raise ValueError(f"Expected time in HH:MM format, got {value!r}.")
    hour = int(match.group("h"))
    minute = int(match.group("m"))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Time out of range: {value!r}.")
    return hour, minute


def normalize_day(day: int | str) -> int:
    """Normalize a weekday integer (0..7) or name to cron weekday (0=Sun..6=Sat)."""
    if isinstance(day, bool):
        raise ValueError(f"Invalid weekday value: {day!r}.")
    if isinstance(day, int):
        if 0 <= day <= 7:
            return 0 if day == 7 else day
        raise ValueError(f"Weekday must be between 0 and 7, got {day!r}.")
    key = day.strip().lower()
    if key in _WEEKDAYS:
        return _WEEKDAYS[key]
    raise ValueError(f"Invalid weekday name: {day!r}.")


def eval_predicate(pred: Callable[..., Any], now: datetime) -> bool:
    """Invoke a zero-arg or single-arg (datetime) schedule filter predicate."""
    try:
        param_count = len(inspect.signature(pred).parameters)
    except (TypeError, ValueError):
        return bool(pred(now))
    return bool(pred()) if param_count == 0 else bool(pred(now))


def lock_key_for(task_name: str) -> str:
    """Compute a deterministic cache lock key for a scheduled task name."""
    digest = hashlib.sha256(task_name.encode("utf-8")).hexdigest()
    return f"schedule:{digest}"
