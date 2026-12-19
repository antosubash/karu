"""Exact Decimal parsing, construction, rounding, and serialization helpers."""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

__all__ = [
    "Decimal",
    "from_db",
    "from_int",
    "parse",
    "quantize",
    "to_json_str",
    "zero",
]


def _ensure_finite(value: Decimal) -> Decimal:
    if not value.is_finite():
        raise ValueError(f"Decimal value must be finite, got {value!r}.")
    return value


def parse(value: str | int | float | Decimal) -> Decimal:
    """Parse a finite Decimal from str, int, float, or Decimal.

    Rejects booleans, NaN, infinities, and invalid strings with ValueError.
    Converts floats via str(value) to avoid binary floating-point artifacts.
    """
    if isinstance(value, bool):
        raise ValueError("Boolean values cannot be parsed as Decimal.")
    if isinstance(value, Decimal):
        return _ensure_finite(value)
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Float value must be finite, got {value!r}.")
        return _ensure_finite(Decimal(str(value)))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("Cannot parse an empty string as Decimal.")
        try:
            parsed = Decimal(text)
        except InvalidOperation:
            raise ValueError(f"Invalid decimal string: {value!r}.") from None
        return _ensure_finite(parsed)
    raise ValueError(f"Cannot parse Decimal from type {type(value).__name__}.")


def from_int(value: int, *, scale: int = 0) -> Decimal:
    """Build an exact Decimal equal to value * 10**(-scale)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("value must be an int (not bool).")
    if isinstance(scale, bool) or not isinstance(scale, int) or scale < 0:
        raise ValueError("scale must be a non-negative integer.")
    if scale == 0:
        return Decimal(value)
    sign = 1 if value < 0 else 0
    digits = tuple(int(ch) for ch in str(abs(value)))
    return Decimal((sign, digits, -scale))


def quantize(value: Decimal, places: int = 2, rounding: str = ROUND_HALF_UP) -> Decimal:
    """Round a finite Decimal to a fixed number of fractional places."""
    if not isinstance(value, Decimal):
        raise ValueError(f"Expected Decimal, got {type(value).__name__}.")
    _ensure_finite(value)
    if isinstance(places, bool) or not isinstance(places, int) or places < 0:
        raise ValueError("places must be a non-negative integer.")
    quantum = Decimal(1) if places == 0 else Decimal(1).scaleb(-places)
    return value.quantize(quantum, rounding=rounding)


def zero() -> Decimal:
    """Return Decimal('0')."""
    return Decimal("0")


def from_db(value: Any) -> Decimal | None:
    """Convert a database column value to Decimal, passing None through."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise TypeError("Boolean values cannot be converted to Decimal.")
    if isinstance(value, Decimal):
        return _ensure_finite(value)
    if isinstance(value, (str, int, float)):
        return parse(value)
    raise TypeError(f"Cannot convert {type(value).__name__} to Decimal.")


def to_json_str(value: Decimal) -> str:
    """Serialize a finite Decimal to a plain non-scientific string."""
    if not isinstance(value, Decimal):
        raise ValueError(f"Expected Decimal, got {type(value).__name__}.")
    _ensure_finite(value)
    return format(value, "f")
