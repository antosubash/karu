"""Turn a plural rule into a lookup table that browsers can use."""

from __future__ import annotations

import gettext
from typing import Final

__all__ = ["plural_table"]

_TABLE_SIZE: Final = 200
_MILLION: Final = 1_000_000
_SAMPLES: Final = (*range(2_000), *range(10_000, 10_130), 100_000, 1_000_001, 2_000_000)


def _look_up(table: list[int], n: int) -> int:
    if n < _TABLE_SIZE:
        return table[n]
    return table[_TABLE_SIZE] if n % _MILLION == 0 else table[100 + n % 100]


def plural_table(expression: str) -> list[int]:
    """Turn a plural expression into the table that ``useI18n`` reads.

    Entries 0 to 199 are the form for that number. Larger numbers use ``100 + n % 100``, and
    entry 200 is for whole millions, which some languages treat specially. A table keeps the
    browser from having to evaluate an expression from a translation file.
    """
    rule = gettext.c2py(expression)
    table = [rule(n) for n in range(_TABLE_SIZE)]
    table.append(rule(_MILLION))
    if any(_look_up(table, n) != rule(n) for n in _SAMPLES):
        raise ValueError(f"plural rule {expression!r} is not supported in the browser")
    return table
