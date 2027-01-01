"""Internal cron parsing, predicate evaluation, and lock-key helpers for karu.schedule."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import datetime
from types import MappingProxyType
from typing import Any

from karu._internal.callables import await_if_needed, takes_positional
from karu.schedule._events import SKIP_ONE_SERVER, SKIP_OVERLAPPING

__all__ = [
    "acquire_schedule_guards",
    "between_window",
    "eval_predicate",
    "normalize_day",
    "parse_hhmm",
    "require_croniter",
]

_HHMM_RE = re.compile(r"^(?P<h>\d{1,2}):(?P<m>\d{2})$")
_WEEKDAYS = MappingProxyType(
    {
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
)


def require_croniter() -> Any:
    """Lazy-import croniter so karu without [schedule] still imports cleanly."""
    try:
        from croniter import croniter
    except ImportError as exc:
        raise RuntimeError(
            'croniter is required for karu.schedule; install with `uv add "karu[schedule]"`.'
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


def between_window(start: str, end: str) -> Callable[[datetime], bool]:
    """Build a predicate matching datetimes inside the HH:MM [start, end] window."""
    sh, sm = parse_hhmm(start)
    eh, em = parse_hhmm(end)
    start_m = sh * 60 + sm
    end_m = eh * 60 + em

    def _in_window(dt: datetime) -> bool:
        cur = dt.hour * 60 + dt.minute
        return start_m <= cur <= end_m if start_m <= end_m else cur >= start_m or cur <= end_m

    return _in_window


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


async def eval_predicate(pred: Callable[..., Any], now: datetime) -> bool:
    """Call a sync or async schedule filter that takes no argument or the current datetime."""
    result = pred(now) if takes_positional(pred, 1, default=True, optional=True) else pred()
    return bool(await await_if_needed(result))


def _guard_key(prefix: str, task_key: str) -> str:
    return f"{prefix}:{hashlib.sha256(task_key.encode('utf-8')).hexdigest()}"


async def acquire_schedule_guards(
    app: Any, task: Any, task_key: str, current: datetime | None
) -> tuple[Any, str]:
    """Acquire per-slot on_one_server key and overlap lock; returns (lock, skip_reason).

    The task may run when ``skip_reason`` is empty. ``current`` is None for a run outside the
    schedule, which no other server can have taken. ``task_key`` identifies the task, and must be
    the same on every server.
    """
    if task._on_one_server and current is not None:
        cfg = getattr(app, "config", None)
        env_name = str(getattr(getattr(cfg, "app", None), "env", "")).strip().lower()
        cluster = bool(getattr(getattr(cfg, "app", None), "cluster", False))
        if env_name != "testing":
            from karu.cache.stores_extra import has_local_locks

            if has_local_locks(app.cache, cluster=cluster):
                from karu._boot_lifecycle import log_app_warning

                log_app_warning(
                    getattr(app, "logger", None),
                    "schedule.on_one_server_local_cache",
                    f"Scheduled task {task_key!r} uses on_one_server() with a non-shared cache; "
                    "set CACHE_DRIVER=redis or CACHE_DRIVER=database so multiple nodes do not "
                    "run it twice.",
                )
        slot = current.strftime("%Y%m%d%H%M")
        ttl = max(60.0, float(task._overlap_ttl))
        key = f"{_guard_key('schedule:once', task_key)}:{slot}"
        if not await app.cache.add(key, True, ttl=ttl):
            return None, SKIP_ONE_SERVER
    if task._overlap:
        lock = app.cache.lock(_guard_key("schedule", task_key), seconds=task._overlap_ttl)
        # The lock may have expired while the task is still running in this process.
        if task._running or task._in_thread or not await lock.acquire():
            return None, SKIP_OVERLAPPING
        return lock, ""
    return None, ""
