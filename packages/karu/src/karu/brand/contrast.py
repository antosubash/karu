"""WCAG contrast checks for theme tokens."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from karu.brand.models import ColorValue, ThemeTokens

__all__ = ["contrast_problems", "contrast_ratio", "hex_color"]

_HEX_RE = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")

# (foreground token, background token, lowest ratio): 4.5 for text, 3 for the edge of a control.
_PAIRS: tuple[tuple[str, str, float], ...] = (
    ("ink", "bg", 4.5),
    ("ink", "surface", 4.5),
    ("ink", "surface_subtle", 4.5),
    ("ink_muted", "bg", 4.5),
    ("ink_muted", "surface", 4.5),
    ("ink_muted", "surface_subtle", 4.5),
    ("accent", "bg", 4.5),
    ("accent", "surface", 4.5),
    ("on_accent", "accent", 4.5),
    ("on_danger", "danger", 4.5),
    ("danger", "bg", 4.5),
    ("danger", "surface", 4.5),
    ("danger", "danger_surface", 4.5),
    ("success", "success_surface", 4.5),
    ("warning", "warning_surface", 4.5),
    ("accent", "accent_surface", 4.5),
    ("field_border", "surface", 3.0),
)


def _luminance(color: str) -> float:
    digits = color[1:]
    if len(digits) == 3:
        digits = "".join(digit * 2 for digit in digits)
    channels = (int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4))
    red, green, blue = (
        channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ratio(first: str, second: str) -> float:
    """Return the WCAG contrast ratio, from 1 to 21, of two ``#rgb`` or ``#rrggbb`` colors."""
    for color in (first, second):
        if _HEX_RE.fullmatch(color) is None:
            raise ValueError(f"contrast_ratio() needs #rgb or #rrggbb colors, got {color!r}.")
    darker, lighter = sorted((_luminance(first), _luminance(second)))
    return (lighter + 0.05) / (darker + 0.05)


def hex_color(value: ColorValue | None, mode: str) -> str | None:
    """The hex color of ``value`` in ``mode``, or ``None`` if only a browser can work it out."""
    color = value if value is None or isinstance(value, str) else getattr(value, mode)
    return color if color is not None and _HEX_RE.fullmatch(color) else None


def contrast_problems(tokens: ThemeTokens) -> list[str]:
    """Describe each pair of ``tokens`` that is too hard to read by WCAG level AA.

    Only hex colors are compared. Other notations, and tokens left for the stylesheet to
    calculate, are skipped.
    """
    problems: list[str] = []
    for mode in tokens.color_scheme.split():
        for front, back, lowest in _PAIRS:
            first = hex_color(getattr(tokens, front), mode)
            second = hex_color(getattr(tokens, back), mode)
            if first is None or second is None:
                continue
            ratio = contrast_ratio(first, second)
            if ratio < lowest:
                problems.append(
                    f"{front} ({first}) on {back} ({second}) has a contrast of {ratio:.2f}:1 "
                    f"in {mode} mode, and needs {lowest:g}:1"
                )
    return problems
