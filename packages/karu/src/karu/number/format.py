"""Human-readable number formatting utilities for Karu."""

from __future__ import annotations

import builtins
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from types import MappingProxyType
from typing import Final

__all__ = [
    "abbreviate",
    "cents",
    "clamp",
    "currency",
    "file_size",
    "format",
    "ordinal",
    "percentage",
]

_CURRENCY_SYMBOLS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "USD": "$",
        "EUR": "€",
        "GBP": "£",
        "JPY": "¥",
        "INR": "₹",
        "CAD": "CA$",
        "AUD": "A$",
    }
)

_FILE_SIZE_UNITS: Final[tuple[str, ...]] = ("B", "KB", "MB", "GB", "TB", "PB")
_ABBREVIATE_UNITS: Final[tuple[str, ...]] = ("", "K", "M", "B", "T")
_KILO_BINARY: Final[Decimal] = Decimal(1024)
_KILO_DECIMAL: Final[Decimal] = Decimal(1000)


def _to_finite_decimal(value: int | float | Decimal) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("Boolean values are not valid numbers.")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        dec = Decimal(str(value))
    else:
        raise TypeError(f"Unsupported numeric type: {type(value).__name__}.")
    if not dec.is_finite():
        raise ValueError(f"Number must be finite, got {value!r}.")
    return dec


def _validate_precision(precision: int | None, max_precision: int | None) -> None:
    if precision is not None and (isinstance(precision, bool) or precision < 0):
        raise ValueError("precision must be a non-negative integer.")
    if max_precision is not None and (isinstance(max_precision, bool) or max_precision < 0):
        raise ValueError("max_precision must be a non-negative integer.")
    if precision is not None and max_precision is not None and max_precision < precision:
        raise ValueError("max_precision must be greater than or equal to precision.")


def _round_decimal(value: Decimal, places: int) -> Decimal:
    quantum = Decimal(1) if places == 0 else Decimal(1).scaleb(-places)
    rounded = value.quantize(quantum, rounding=ROUND_HALF_UP)
    if rounded == 0:
        return Decimal(0).quantize(quantum)
    return rounded


def _group_digits(whole: str, group_sep: str) -> str:
    if not group_sep or len(whole) <= 3:
        return whole
    groups: list[str] = []
    for end in range(len(whole), 0, -3):
        groups.append(whole[max(0, end - 3) : end])
    return group_sep.join(reversed(groups))


def _format_decimal(
    value: Decimal,
    *,
    precision: int | None = None,
    max_precision: int | None = None,
    group_sep: str = ",",
    decimal_sep: str = ".",
) -> str:
    _validate_precision(precision, max_precision)
    if max_precision is not None:
        dec = _round_decimal(value, max_precision)
        min_places = precision if precision is not None else 0
    elif precision is not None:
        dec = _round_decimal(value, precision)
        min_places = precision
    else:
        dec = Decimal(0) if value == 0 else value
        min_places = 0

    text = builtins.format(dec, "f")
    sign = ""
    if text.startswith("-"):
        sign, text = "-", text[1:]

    if "." in text:
        whole, frac = text.split(".", 1)
    else:
        whole, frac = text, ""

    if max_precision is not None and frac:
        stripped = frac.rstrip("0")
        if len(stripped) < min_places:
            frac = stripped + ("0" * (min_places - len(stripped)))
        else:
            frac = stripped

    grouped = _group_digits(whole, group_sep)
    if frac:
        return f"{sign}{grouped}{decimal_sep}{frac}"
    return f"{sign}{grouped}"


def format(
    value: int | float | Decimal,
    *,
    precision: int | None = None,
    max_precision: int | None = None,
    group_sep: str = ",",
    decimal_sep: str = ".",
) -> str:
    """Format a finite number with grouping, decimal separator, and rounding."""
    dec = _to_finite_decimal(value)
    return _format_decimal(
        dec,
        precision=precision,
        max_precision=max_precision,
        group_sep=group_sep,
        decimal_sep=decimal_sep,
    )


def _format_currency_value(value: Decimal, *, code: str, precision: int) -> str:
    upper = code.upper()
    formatted = _format_decimal(value, precision=precision)
    sign = ""
    if formatted.startswith("-"):
        sign, formatted = "-", formatted[1:]
    symbol = _CURRENCY_SYMBOLS.get(upper)
    if symbol is not None:
        return f"{sign}{symbol}{formatted}"
    return f"{sign}{upper} {formatted}"


def currency(
    value: int | float | Decimal,
    *,
    currency: str = "USD",
    precision: int = 2,
) -> str:
    """Format a monetary amount with currency symbol or uppercase ISO code."""
    dec = _to_finite_decimal(value)
    return _format_currency_value(dec, code=currency, precision=precision)


def cents(amount_cents: int, *, currency: str = "USD") -> str:
    """Format an exact integer amount of cents without floating-point rounding."""
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise TypeError("amount_cents must be an int.")
    amount = Decimal(amount_cents).scaleb(-2)
    return _format_currency_value(amount, code=currency, precision=2)


def _format_scaled(
    value: Decimal,
    *,
    step: Decimal,
    units: tuple[str, ...],
    unit_sep: str,
    precision: int,
    max_precision: int | None,
) -> str:
    _validate_precision(precision, max_precision)
    round_places = max_precision if max_precision is not None else precision
    scaled = value
    idx = 0
    while idx < len(units) - 1 and abs(_round_decimal(scaled, round_places)) >= step:
        scaled = scaled / step
        idx += 1
    formatted = _format_decimal(scaled, precision=precision, max_precision=max_precision)
    unit = units[idx]
    if unit:
        return f"{formatted}{unit_sep}{unit}"
    return formatted


def file_size(
    bytes_count: int | float,
    *,
    precision: int = 0,
    max_precision: int | None = None,
) -> str:
    """Format a byte count in 1024-based units (B, KB, MB, GB, TB, PB)."""
    dec = _to_finite_decimal(bytes_count)
    return _format_scaled(
        dec,
        step=_KILO_BINARY,
        units=_FILE_SIZE_UNITS,
        unit_sep=" ",
        precision=precision,
        max_precision=max_precision,
    )


def abbreviate(
    value: int | float | Decimal,
    *,
    precision: int = 0,
    max_precision: int | None = None,
) -> str:
    """Abbreviate large numbers with K, M, B, or T suffixes."""
    dec = _to_finite_decimal(value)
    return _format_scaled(
        dec,
        step=_KILO_DECIMAL,
        units=_ABBREVIATE_UNITS,
        unit_sep="",
        precision=precision,
        max_precision=max_precision,
    )


def percentage(
    value: int | float | Decimal,
    *,
    precision: int = 0,
    max_precision: int | None = None,
) -> str:
    """Format a numeric value with a trailing percent sign."""
    dec = _to_finite_decimal(value)
    formatted = _format_decimal(dec, precision=precision, max_precision=max_precision)
    return f"{formatted}%"


def ordinal(value: int) -> str:
    """Format an integer with its English ordinal suffix (1st, 2nd, 3rd, 4th)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("ordinal value must be an int.")
    magnitude = abs(value)
    mod100 = magnitude % 100
    suffix = "th" if 11 <= mod100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(magnitude % 10, "th")
    return f"{value}{suffix}"


def clamp[T: (int, float, Decimal)](value: T, min_val: T, max_val: T) -> T:
    """Clamp value to the inclusive range [min_val, max_val]."""
    if min_val > max_val:
        raise ValueError("min_val must be less than or equal to max_val.")
    if value < min_val:
        return min_val
    if value > max_val:
        return max_val
    return value
