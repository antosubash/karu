"""App-timezone resolution for display/calendar helpers (storage and ``now()`` stay UTC)."""

from __future__ import annotations

from datetime import UTC, datetime, tzinfo
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from karu._internal.scope import current_unit

__all__ = ["app_timezone", "resolve_timezone", "to_show"]


@lru_cache(maxsize=64)
def _zone(name: str) -> tzinfo:
    if name.strip().upper() in {"UTC", "Z", "ETC/UTC"}:
        return UTC
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(
            f"Unknown timezone {name!r}; use an IANA name such as 'Europe/London'."
        ) from exc


def resolve_timezone(tz: str | tzinfo | None = None) -> tzinfo:
    """Return ``tz`` as a tzinfo; ``None`` means the current app's ``APP_TIMEZONE``."""
    if tz is None:
        return app_timezone()
    if isinstance(tz, str):
        return _zone(tz)
    return tz


def app_timezone() -> tzinfo:
    """The active app's ``APP_TIMEZONE`` (``cfg.app.timezone``), or UTC outside a scope."""
    unit = current_unit()
    app = getattr(unit, "app", None) if unit is not None else None
    name = getattr(getattr(getattr(app, "config", None), "app", None), "timezone", None)
    return _zone(name) if isinstance(name, str) and name else UTC


def to_show(value: datetime) -> datetime:
    """Return a moment in ``APP_TIMEZONE``, for people to read. A naive one is read as UTC.

    Python has no years before 1 or after 9999. A moment that would get there, such as a date that
    stands for "never", keeps the zone that it has: one odd value must not break a whole page.
    """
    moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    try:
        return moment.astimezone(app_timezone())
    except OverflowError:
        return moment
