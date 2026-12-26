"""Clock-aware datetime and calendar helpers.

``now()``/``parse()`` and arithmetic are UTC; "calendar day" helpers (``today``,
``is_today``, ``start_of_day``, ``end_of_day``, ``local``) use the app's ``APP_TIMEZONE``
unless ``tz=`` is given. Results of ``start_of_day``/``end_of_day`` are returned in UTC.
"""

from __future__ import annotations

import calendar
import contextlib
from datetime import UTC, datetime, timedelta, tzinfo
from datetime import date as dt_date

from karu._internal.clock import ensure_utc
from karu._internal.scope import current_unit
from karu.dates._tz import app_timezone, resolve_timezone

__all__ = [
    "add_days",
    "add_hours",
    "add_minutes",
    "add_months",
    "app_timezone",
    "diff_in_days",
    "diff_in_seconds",
    "end_of_day",
    "is_future",
    "is_past",
    "is_today",
    "local",
    "now",
    "parse",
    "start_of_day",
    "today",
]


def now() -> datetime:
    """Return current UTC datetime from the active UnitScope clock, or wall clock."""
    unit = current_unit()
    if unit is not None:
        return ensure_utc(unit.clock.now())
    return datetime.now(UTC)


def today(tz: str | tzinfo | None = None) -> dt_date:
    """Return today's calendar date in ``tz`` (default: the app's ``APP_TIMEZONE``)."""
    return now().astimezone(resolve_timezone(tz)).date()


def local(
    value: str | datetime | dt_date | None = None, tz: str | tzinfo | None = None
) -> datetime:
    """Return ``value`` (default ``now()``) converted to ``tz`` (default ``APP_TIMEZONE``)."""
    moment = now() if value is None else parse(value)
    return moment.astimezone(resolve_timezone(tz))


def from_wall_time(value: datetime, tz: str | tzinfo | None = None) -> datetime:
    """Return what a clock in ``tz`` (default ``APP_TIMEZONE``) shows as an aware datetime.

    A time that happens twice, when the clocks go back, is the first of the two. A time that the
    clocks skip when they go forward raises a ``ValueError``. An aware value is returned as is.
    """
    if value.tzinfo is not None:
        return value
    zone = resolve_timezone(tz)
    aware = value.replace(tzinfo=zone, fold=0)
    try:
        back = aware.astimezone(UTC).astimezone(zone)
    except OverflowError:  # at the very start or end of Python's years
        return aware
    if back.replace(tzinfo=None) != value.replace(fold=0):
        raise ValueError(f"{value:%H:%M} does not exist on {value.date()} in {zone}.")
    return aware


def to_datetime_local(value: str | datetime | None, tz: str | tzinfo | None = None) -> str:
    """Return the value of an ``<input type="datetime-local">``: the time in ``tz``, to the minute.

    ``tz`` is ``APP_TIMEZONE`` by default, and a moment without a zone is read as UTC. A string,
    such as old input, is returned as it is, and ``None`` is ``""``.
    """
    if value is None or isinstance(value, str):
        return value or ""
    moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    try:
        moment = moment.astimezone(resolve_timezone(tz))
    except OverflowError:  # not in the years 1 to 9999 there
        return ""
    return moment.replace(tzinfo=None).isoformat(timespec="minutes")


def parse(value: str | datetime | dt_date) -> datetime:
    """Parse an ISO-8601 string, date, or datetime into a timezone-aware UTC datetime."""
    if isinstance(value, datetime):
        return ensure_utc(value)
    if isinstance(value, dt_date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Cannot parse empty date string.")
    parsed = datetime.fromisoformat(cleaned)
    return ensure_utc(parsed)


def is_past(value: str | datetime | dt_date) -> bool:
    """Return True when value is strictly before now()."""
    return parse(value) < now()


def is_future(value: str | datetime | dt_date) -> bool:
    """Return True when value is strictly after now()."""
    return parse(value) > now()


def is_today(value: str | datetime | dt_date, tz: str | tzinfo | None = None) -> bool:
    """Return True when value falls on today's calendar date in ``tz`` (default app tz)."""
    return _local_day(value, tz).date() == today(tz)


def _date_only(value: str | datetime | dt_date | None) -> str | datetime | dt_date | None:
    """Turn a string without a time, such as ``"2026-07-01"``, into the calendar date it names."""
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            return dt_date.fromisoformat(value.strip())
    return value


def _local_day(value: str | datetime | dt_date | None, tz: str | tzinfo | None) -> datetime:
    zone = resolve_timezone(tz)
    value = _date_only(value)
    if isinstance(value, dt_date) and not isinstance(value, datetime):
        return datetime(value.year, value.month, value.day, tzinfo=zone)
    return local(value, zone)


def start_of_day(
    value: str | datetime | dt_date | None = None, tz: str | tzinfo | None = None
) -> datetime:
    """Return the UTC instant of local midnight (``tz``, default app tz) for value/now()."""
    moment = _local_day(value, tz).replace(hour=0, minute=0, second=0, microsecond=0)
    return moment.astimezone(UTC)


def end_of_day(
    value: str | datetime | dt_date | None = None, tz: str | tzinfo | None = None
) -> datetime:
    """Return the UTC instant of local 23:59:59.999999 (``tz``, default app tz)."""
    moment = _local_day(value, tz).replace(hour=23, minute=59, second=59, microsecond=999999)
    return moment.astimezone(UTC)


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
