"""Dates and numbers written the way the current language writes them, using Babel."""

from __future__ import annotations

import re
from datetime import date, datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from karu._internal.clock import ensure_utc
from karu._internal.errors import KaruError
from karu.dates import app_timezone
from karu.i18n._translate import current_locale
from karu.i18n.catalog import parents

if TYPE_CHECKING:
    from babel import Locale

_QUOTED = re.compile(r"'[^']*'")

__all__ = [
    "format_currency",
    "format_date",
    "format_datetime",
    "format_decimal",
    "format_percent",
    "format_time",
]


def _babel_locale() -> Locale:
    try:
        from babel import Locale, UnknownLocaleError
    except ImportError as exc:
        raise KaruError(
            "Formatting for a language needs Babel: install karu[i18n]. For one fixed format, "
            'templates have the strftime filter: {{ value|strftime("%Y-%m-%d %H:%M") }}.'
        ) from exc
    tag = current_locale()
    for candidate in parents(tag):
        try:
            return Locale.parse(candidate, sep="-")
        except (UnknownLocaleError, ValueError):
            continue
    raise KaruError(f"Babel has no formats for the language {tag!r}.")


def _required(value: Any, name: str, expected: type | tuple[type, ...]) -> None:
    # Babel would format today's date for None, which looks like real data.
    if not isinstance(value, expected) or isinstance(value, bool):
        raise TypeError(f"{name}() can't format {value!r}; check for a missing value first.")


def _names_zone(format: str) -> bool:
    """Whether a time ``format`` shows the time zone, by name or as a pattern letter."""
    if format in ("short", "medium"):
        return False
    return format in ("long", "full") or bool(set("zZOvVXx") & set(_QUOTED.sub("", format)))


def format_date(value: date, format: str = "medium") -> str:
    """Format a date. A ``datetime`` is first moved to ``APP_TIMEZONE``.

    ``format`` is ``short``, ``medium``, ``long``, ``full`` or a pattern such as ``MMMM y``.
    """
    _required(value, "format_date", date)
    locale = _babel_locale()
    from babel import dates

    if isinstance(value, datetime):
        value = ensure_utc(value).astimezone(app_timezone()).date()
    return dates.format_date(value, format, locale=locale)


def format_datetime(value: datetime, format: str = "medium") -> str:
    """Format a moment in ``APP_TIMEZONE``; a naive ``datetime`` is read as UTC."""
    _required(value, "format_datetime", datetime)
    locale = _babel_locale()
    from babel import dates

    zone = app_timezone()
    return dates.format_datetime(
        ensure_utc(value).astimezone(zone), format, tzinfo=zone, locale=locale
    )


def format_time(value: time | datetime, format: str = "medium") -> str:
    """Format a time of day. A ``datetime`` is first moved to ``APP_TIMEZONE``.

    A plain ``time`` has no time zone, so ``long``, ``full`` and patterns that name a zone, such
    as ``HH:mm z``, raise for it.
    """
    _required(value, "format_time", (time, datetime))
    if not isinstance(value, datetime) and value.tzinfo is None and _names_zone(format):
        # Babel would call it UTC.
        raise ValueError(f"A time without a date has no time zone to show as {format!r}.")
    locale = _babel_locale()
    from babel import dates

    if isinstance(value, datetime):
        zone = app_timezone()
        return dates.format_time(
            ensure_utc(value).astimezone(zone), format, tzinfo=zone, locale=locale
        )
    return dates.format_time(value, format, locale=locale)


def format_decimal(value: int | float | Decimal, format: str | None = None) -> str:
    """Format a number with the language's separators."""
    _required(value, "format_decimal", (int, float, Decimal))
    locale = _babel_locale()
    from babel import numbers

    return numbers.format_decimal(value, format, locale=locale)


def format_currency(value: int | float | Decimal, currency: str, format: str | None = None) -> str:
    """Format an amount of money in ``currency``, an ISO code such as ``EUR``."""
    _required(value, "format_currency", (int, float, Decimal))
    locale = _babel_locale()
    from babel import numbers

    return numbers.format_currency(value, currency.upper(), format, locale=locale)


def format_percent(value: int | float | Decimal, format: str | None = None) -> str:
    """Format a fraction as a percentage: ``0.25`` becomes ``25%``."""
    _required(value, "format_percent", (int, float, Decimal))
    locale = _babel_locale()
    from babel import numbers

    return numbers.format_percent(value, format, locale=locale)
