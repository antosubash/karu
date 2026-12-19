"""Clock-aware UTC datetime and calendar helpers."""

from __future__ import annotations

import calendar
from datetime import UTC, datetime, timedelta
from datetime import date as dt_date

from karu._internal.scope import current_unit

__all__ = [
    "add_days",
    "add_hours",
    "add_minutes",
    "add_months",
    "diff_in_days",
    "diff_in_seconds",
    "end_of_day",
    "is_future",
    "is_past",
    "is_today",
    "now",
    "parse",
    "start_of_day",
    "today",
]


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def now() -> datetime:
    """Return current UTC datetime from the active UnitScope clock, or wall clock."""
    unit = current_unit()
    if unit is not None:
        return _ensure_utc(unit.clock.now())
    return datetime.now(UTC)


def today() -> dt_date:
    """Return today's UTC calendar date from the active clock."""
    return now().date()


def parse(value: str | datetime | dt_date) -> datetime:
    """Parse an ISO-8601 string, date, or datetime into a timezone-aware UTC datetime."""
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if isinstance(value, dt_date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Cannot parse empty date string.")
    parsed = datetime.fromisoformat(cleaned)
    return _ensure_utc(parsed)


def is_past(value: str | datetime | dt_date) -> bool:
    """Return True when value is strictly before now()."""
    return parse(value) < now()


def is_future(value: str | datetime | dt_date) -> bool:
    """Return True when value is strictly after now()."""
    return parse(value) > now()


def is_today(value: str | datetime | dt_date) -> bool:
    """Return True when value falls on today's UTC calendar date."""
    return parse(value).date() == today()


def start_of_day(value: str | datetime | dt_date | None = None) -> datetime:
    """Return 00:00:00.000000 UTC for value (or now() when omitted)."""
    moment = now() if value is None else parse(value)
    return moment.replace(hour=0, minute=0, second=0, microsecond=0)


def end_of_day(value: str | datetime | dt_date | None = None) -> datetime:
    """Return 23:59:59.999999 UTC for value (or now() when omitted)."""
    moment = now() if value is None else parse(value)
    return moment.replace(hour=23, minute=59, second=59, microsecond=999999)


def add_days(value: str | datetime | dt_date, days: int) -> datetime:
    """Return value shifted by days."""
    return parse(value) + timedelta(days=days)


def add_hours(value: str | datetime | dt_date, hours: float) -> datetime:
    """Return value shifted by hours."""
    return parse(value) + timedelta(hours=hours)


def add_minutes(value: str | datetime | dt_date, minutes: float) -> datetime:
    """Return value shifted by minutes."""
    return parse(value) + timedelta(minutes=minutes)


def add_months(value: str | datetime | dt_date, months: int) -> datetime:
    """Return value shifted by calendar months, clamping the day to month end."""
    moment = parse(value)
    month_index = (moment.month - 1) + months
    year = moment.year + (month_index // 12)
    month = (month_index % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return moment.replace(year=year, month=month, day=min(moment.day, last_day))


def diff_in_days(a: str | datetime | dt_date, b: str | datetime | dt_date) -> int:
    """Return signed whole-day difference (a - b)."""
    return (parse(a) - parse(b)).days


def diff_in_seconds(a: str | datetime | dt_date, b: str | datetime | dt_date) -> float:
    """Return signed second difference (a - b)."""
    return (parse(a) - parse(b)).total_seconds()
